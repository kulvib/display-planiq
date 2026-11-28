# 68N-D1 — exact approved 1252 artifact and resumable storage rotation

Approved immutable candidate source: d2f3516e8322720f8bf3aad8325db3a2bfd03a70. Build #59 (46139248741), approval #39 (46139639652), archive #10 (46139886409). GitHub release 461507645, asset 804314409, exact approved SHA256 8ddabdb5429f116b93a4b3ee7433c09572bcc8d8cbeda18160ececb5dde130a1, 223897600 bytes. Source pin records the actual verified build/approval/archive metadata. The archive is transport-only; no active catalog or control flags are changed by this PR.

The 1251 updater source at 16bfb850aea148894b6d1cb28a09c7e6e188323c uses the exact observed success, health-check and rollback fields consumed by the 1252 observation contract. This is source compatibility, not a physical recovery proof. The first 1251 -> 1252 transition still executes old controller code.

New operator script defaults to dry run and accepts only exact original 1248/1250/1251, intermediate 1250/1251, or final 1250/1251/1252 states. It reuses the already verified closed 1251 PostgreSQL dependency gate and the existing file-locking prune/publish implementation. Apply requires explicit local dependency attestation, fresh sole Viborg1, revision 3, no deployment, rollout, system command, live enrollment/provisioning or rollback authority. It fetches and verifies both the outgoing 1248 external archive and the incoming 1252 TAR before pruning, validates the incoming manifest including installer hash, and rechecks DB and store before mutations. The local old archive is removed only after the external copy is byte-verified. No deletion from GitHub. Interrupted state with exactly two predecessors is resumable; if publication succeeds but audit transaction fails, the exact final store can be verified on retry but the original success audit may be absent. No automatic recovery claim is made.

This batch adds artifact-bound source and rotation machinery; no execution is authorized by CI or by merging this PR. No new deployment route or Remote Desktop admission is opened. Do not execute rotation until the follow-on 1252 authorization/admission, operator recovery and frontend integration have been reviewed, CI is green, and Render runtime plus local dependency preflight have been independently confirmed. No new client release build. Active standard remains 1251. Do not modify the approved candidate bytes.


## Managed rollout release gate (follow-on implementation)

The registry, catalog and DB remain closed. No activation is implied by a green
CI, a successfully published TAR or a successful review. Before merging, review
the entire draft and CI. Deploy reviewed source while still closed, verify the
actual Render commit and exact pre-rotation store. Capture/verify recovery
evidence for the existing `closed-1251-r3` profile if staging capacity and
operator-approved private storage are available. Run the existing
`scripts/reconcile_clientflow_1252_store.py` dry run, then only after the actual
local dependency check and explicit authorization use its apply mode. Never
reuse the 1251 profile after rotation: select
`closed-1251-r3-1252-retained` with `scripts/display_recovery_68n.py`.
This retains exact 1250/1251/1252 while control/catalog remain 1251 revision 3.

After the exact store is verified, run
`python scripts/review_clientflow_managed_activation.py --activation` on Render
with the reviewed deployed source. It uses a read-only repeatable-read
transaction. It checks the source control/catalog/interlocks, all three stored
artifacts, active deployments, unresolved recovery and per-client compatibility.
It cannot attest offline host dependencies, accept recovery, enable a policy,
or make a deployment. The explicit Git-reviewed registry enabled flag and
updated pin require a separate reviewed source change after the actual checks.
Only a superadmin's reauthenticated ordinary managed order can then authorize
one or several compatible clients. Four simultaneous slots, 200 clients per
order. First physical acceptance exercises the old 1251 updater, not 1252's
future recovery capabilities. Promotion requires genuine independent physical
and recovery evidence; `--promotion` only produces a proposal, not a DB rebind.
Do not invent a second reviewer or claim a recovery exercise that did not occur.


## Closed standard promotion implementation

After actual physical and recovery acceptance, close new managed orders with
the reviewed registry flag. A reauthenticated superadmin may record a human
review at POST /api/clientflow/standard-deployments/managed/physical-acceptance.
The tester must be another active superadmin and the physical and recovery
references must be distinct. This is the existing two-person governance
contract; it is a reviewer attestation, not an independently authenticated
tester submission or an automated physical/recovery test. Never invent
references or identities. The exact target installation and canonical status
must already be verified. No catalog, control or order is changed here.

Run the read-only --promotion review, obtain the exact proposed closed
catalog and acceptance ID, then activate the catalog only through Git review
and normal deployment. The exact predecessor control is recognized as pending,
not open; verified installed runtimes may retain Remote Desktop. The operator
then runs the same script with --apply-promotion --confirm-dependency-review
--expected-acceptance-id ID --expected-revision REVISION. The source must be
the reviewed deployed target catalog. The transaction locks client rows then
release control, checks pending/bound identity, real acceptance, exact store,
all active deployments and outstanding release/system authorities, and writes
only closed release control and audit. No artifact removal, fresh install,
rollback, client order or policy opening occurs. Retry on an already bound
exact state is read-only. Independent local dependency review remains mandatory.
No source catalog or registry flag is changed by this PR.


## 68N-G — reviewed managed order activation (2026-11-28)

Operator-supplied 68N-E/F live evidence: local Viborg1 source and predecessor
provenance/structure verified; no staged activation or installation coordinator
owner; 1248 external archive bytes verified before removal; 1250/1251/1252
exact store verified, including 1252 SHA-256
8ddabdb5429f116b93a4b3ee7433c09572bcc8d8cbeda18160ececb5dde130a1.
Closed revision 3 activation review returned eligible_client_ids=[3],
blocked_client_ids=[], store_verified=true, deployment_authorized=false.
Private capture after rotation verified manifest SHA-256
55d70c03f090443a6af903f69ac89d906a10cdc8ebffcf4c904ba45954ec7831.
These are operator-reported results, not an automated physical recovery proof;
the private ephemeral captures do not establish offsite or restore acceptance.

Only active.enabled changes from false to true with a new registry digest.
Catalog, registered artifacts, compatibility edges, DB control and all
fresh-install/downgrade interlocks remain unchanged. No deployment occurs
until a reauthenticated human explicitly places a compatible managed order.
Review/CI and main CI precede backend deploy. Preserve or explicitly account
for ephemeral backup loss before replacing the running Render container.
Do not start a new client release build. Do not mark recovery accepted.
