# 69F-I62K — Browser order and receipt qualification

The real React update and rollback panels are exercised in disposable
Chromium with a loopback-only synthetic API. Exact request payloads,
organization scope, target, source, revision, confirmation and unique
request ID are checked. Synthetic committed responses intentionally have
a mismatched receipt identity; only a subsequent read of the exact
receipt can resolve the result. The fixture requires one update POST and
one POST per selected server/local rollback, with no automatic repost.
Receipt locators must clear only after verification.

Rollback review also now invalidates its inventory, target, password and
confirmation whenever verified live status is lost, even with an unchanged
client and policy revision. Previously the stale review could remain
populated after status returned. Existing pending order locators are not
deleted by this review reset; the existing read-only reconciliation owns them.

The fixture cannot contact Render or Viborg1 and cannot grant installation,
rollback or promotion authority. This is executable synthetic browser
regression, not live browser or physical acceptance. No backend schema,
release policy or production data is changed.
