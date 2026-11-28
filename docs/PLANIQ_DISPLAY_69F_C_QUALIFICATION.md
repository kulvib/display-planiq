# 69F-C – forward physical recovery qualification (draft implementation)

Baseline e254a00d682bd3d04b9c00839826d56be1776650. Operator 69F-A/B observations:
1252 installed with verified provenance; 1251 installed locally; controller idle;
no installation coordination owner; closed revision 3; verified retained three
packages; no database blockers; zero verified rollback rows and zero formal
acceptances. These observations are not a physical recovery test.

## Contract

Do not downgrade 1252, reopen its completed deployment, change immutable
rollback trust, forge journal/events, or set a false physical attestation.
Distinguish incoming failed-update rollback (1251 restored after failed 1252)
from outgoing qualification restoration (1252 restored after failed successor).
The latter proves the current release can be restored, not the former edge.
An explicit server-owned qualification marker and immutable historical edge
are required in addition to the existing same-credential authenticated
rollback start/completion events. Neither is a human physical attestation.

A candidate may be proposed before promotion while the ordinary order policy
and all control gates are closed. Register its exact reviewed artifact and
future edge without changing the active edge or retained contract. Verify
existing packages, independent archive observations, selected online installed
source, database quiescence, security policy and capacity to add a fourth
package without pruning. The pure proposal grants no authority. The ordinary
successor planner may later consume the exact preregistered record/edge after
promotion without duplicating history. The runtime still requires its exact
three-package contract; the draft does not publish or download the fourth TAR.

## Remaining integration in this same draft

- Implement explicit qualification authorization, single selected test client,
  bounded validity, password step-up and server-owned marker; normal order,
  fresh install, fleet, manual rollback and generic legacy paths stay closed.
- Add a separate verified candidate staging/serving path with capacity and
  persistent-store locks, backup/retention holds and restart reconciliation.
  Preserve all three ordinary TAR files. Do not infer publication authority
  from the pure proposal.
- Build and approve actual successor bytes through the canonical workflows.
  Never create a synthetic registration or an approved hash from a fixture.
- Review installed controller's fault boundary and local-console recovery.
  No modification of immutable active code or fabrication of a real journal.
  Implement a bounded, single-use, explicitly authorized fault exercise and
  safe recovery/retry before physical execution.
- Bind acceptance and actual promotion to the same explicit machine proof
  selected in readiness, plus existing human attestation and exact artifact.
  The draft read-only report distinguishes the two kinds of proof; it does
  not yet change the live acceptance/promotion authority.
- Verify native runtime admission, backup, archive retention, backend restart,
  event replay and retry using an actual candidate. One physical window must
  verify restoration and then normal successor installation at the proper stage.

No production data, registry, release catalogue, security policy, service
configuration, installed release or artifact is changed by this draft.
No build/publication/deployment/merge/promotion/rotation authorization.
