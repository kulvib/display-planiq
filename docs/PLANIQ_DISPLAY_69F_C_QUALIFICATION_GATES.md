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
