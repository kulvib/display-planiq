# Qualification authority and physical fault boundary (draft)

This implementation is inactive without a reviewed registered future edge,
private verified TAR, all existing closed interlocks, and the explicit
CLIENTFLOW_QUALIFICATION_ENABLED=1 runtime flag. Never enable that flag yet.
A password-confirmed superadmin order reserves one exact client; it remains
invisible to both updater poll paths until a DPoP-authenticated local arm.
The 30-minute admission window does not cancel an active transaction. Recovery
events remain reportable after expiry or disabling the order flag. Credential
rotation during the exercise is prohibited by the exact credential binding.

The existing 1252 controller executes the new candidate's systemd definitions.
The added ExecStartPre health guard intentionally fails the required stable
updater promotion unit before promotion, only when the root receipt matches
the durable update coordinator, activation intent, client and both approved
installed bundle hashes. The 1252 immutable files are untouched. On source
restoration or a different deployment UUID the guard is inert. A failed
activation must be handled by the real existing transaction; the guard writes
no release state and fabricates no events. The locally attended arming helper
writes its own receipt durably before calling the DPoP arm endpoint. A lost
response is investigated without deleting the receipt.

The receipt is not a remote attestation of root execution. The server verifies
its canonical digest and authenticated recovery history; the operator must
verify the actual systemd failure and local journal, screen, and recovery.
No proof of the physical fault is claimed from CI. If the candidate succeeds
unexpectedly, report the true outcome and stop; never force a manual downgrade.

Remaining integration: full end-to-end authorization and artifact regression
tests, qualification administration UI, physical runbook/console review,
candidate build and immutable registration, and production rotation integration.
Do not merge or deploy this draft and do not build a reused 1252 release.
