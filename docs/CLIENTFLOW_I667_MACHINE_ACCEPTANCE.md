# I667 · ClientFlow technical acceptance and closed promotion review

See [I668 · Formal release review](CLIENTFLOW_I668_FORMAL_REVIEW.md) for the 1273 technical decision, approved archive replay and remaining distribution requirements.

This is the current procedure for the reviewed exercise on a closed general release. Follow the [release runbook](CLIENTFLOW_RELEASE_RUNBOOK.md) for building and installing the release, the [gate inventory](PLANIQ_DISPLAY_69F_C_QUALIFICATION_GATES.md) for each required proof, and the [compatibility policy](CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md) for distribution. No operator can submit a report, supply a client ID, import an approval, or override a gate here.

## Verified baseline on 25 December 2026

| Evidence | Binding and result |
| --- | --- |
| [Main CI](https://github.com/kulvib/display-planiq/actions/runs/51629038671) and Render | `9ca5e04a14b78a02386fc9eda65305e9b953ddec` before I667 |
| [Build](https://github.com/kulvib/display-planiq/actions/runs/51423913734), [matrix](https://github.com/kulvib/display-planiq/actions/runs/51429611562), [approval](https://github.com/kulvib/display-planiq/actions/runs/51433024595) | ClientFlow 1.4.23 / 1273, immutable source `d88c0ae268b7639a115a840b1d2f5734c349b564` |
| Bundle SHA-256 | `7b32a40e82b6dcfa58de0d68cdaf8f8cf246141f01f043db960454495263fa6c`, 235202560 bytes |
| [Live qualification](https://github.com/kulvib/display-planiq/actions/runs/51768903498) | Evidence artifacts 17842207646 and 17841204568. The calendar gate was included. Render observed Viborg1 (client 3) with 33 PASS, zero FAIL and zero NOT_OBSERVED at 09:22:09 and 11:42:54 CET. |
| Calendar | Planned sleep 24 December 22:00 CET, scheduled wake 25 December 09:00 CET. PASS includes authenticated sleep, accepted reboot, new boot, display wake and restored kiosk. These are schedule times. The actual timestamps come from the live proof. |
| I666-B read-only database review | Closed standard 1255, revision 23, target 1273. No physical acceptance row. Quiescence, target and store verified. Existing human promotion review blocked. |
| Compatibility and retention | 22 prepared source paths (1250–1252 and 1254–1272), no ordinary direct-forward certification. Three registered server packages (1255, 1272, 1273). Active plus two previous is the permanent local limit. Verify actual local inventory separately. |

These observations predate the change. They cannot be supplied to the worker or carried across a deployment. They confer no release authority.

## From green CI to a technical decision

1. Require green PR CI before merge and green push CI on the exact new main before deployment. Check automatic build admission, continuation, archive and reconciliation separately. Keep the existing client version, archive, recovery and local pair pins. I667 changes no workflow, client input, release registry, catalog, frontend or database schema. Never dispatch another release to manufacture evidence.
2. After an authorized backend deploy, verify the live SHA. Allow the existing signed live qualification process to collect evidence for that runtime. Check the release ID, observed scope, gate counts and blockers in the Render observation. The [browser contract](CLIENTFLOW_LIVE_OPERATOR_BROWSER_OBSERVATION.md) still separates isolated reads from functional browser evidence. A successful CI job, a signed isolated read and 32 ordinary PASS with calendar deferred are each insufficient.
3. Only a complete observation schedules an independent worker in the existing maintenance slot. The worker takes no report input. It derives the approved fleet (bounded to 200), the unique reviewed exercise and installation epoch. It checks matching status, system and display boot and credentials. It verifies both exact GitHub push CI attempts outside locks, acquires the shared secure artifact directory lock, hashes all three artifacts, and verifies the reviewed registry chain, archive, security policy and every eligible predecessor. Matrix preparation does not certify ordinary upgrades.
4. The worker locks the client then control, resolves the actual installed order, rechecks closed interlocks and rejects any existing human decision. The producer runs in a read-only PostgreSQL transaction sharing the serializable writer's snapshot. All 33 named checks must pass in order. Authenticated recovery follows the actual historical transition. Server and local rollback, return installation, browser, concurrent RD/Livestream and calendar remain mandatory. No hidden-tab or absolute timeout change. Evidence must match the epoch and boot. A replaced store, stale result (over 120 seconds), contention or ambiguity aborts the transaction.
5. The only write is a critical `clientflow_machine_technical_acceptance` audit event with no human actor. Its scope includes release bytes, policy, runtime, installation, boot, credential, approved inventory, registry and security digests. The event retains gate sources, proof digests, CI attempts and proposal digest. No raw browser payload or credential is stored. A transaction advisory lock serializes writers. An existing scope skips repeat hashing and network work during maintenance. A green CI retry alone cannot duplicate a decision. A new boot, installation or deployment requires new evidence. Audit history follows existing retention rules.

## Verify the proposal without changing the standard

Look for `machine_technical_acceptance` and the decision digest. A missing event or `machine_acceptance_pending` calls for investigation. In the deployed Render backend shell, first verify the live main SHA. Use the existing service environment and local PostgreSQL socket.

```bash
(
  set -eu
  cd /opt/display
  gosu display_app env DATABASE_URL='postgresql:///display?host=/run/display-postgres' \
    PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=30000 -c lock_timeout=2000' \
    HLS_BASE_DIR=/tmp/display-hls PYTHONPATH=/opt/display/backend:/opt/display \
    timeout -k 5s 150s python -B scripts/review_clientflow_managed_activation.py --machine-promotion
)
```

The review always rechecks current evidence and the matching audit event. Require the same decision digest, all reviewed sources, `MACHINE_PROMOTION_REVIEW=VERIFIED_ONLY` and all authority flags false. The baseline proposal would keep fleet, fresh install and cutover closed at 1273 / revision 24. This command cannot install that catalog, advance control, authorize rollback, delete packages or open distribution. The separate human path still requires its own genuine evidence. Never pass a machine digest to `--apply-promotion`.

| Condition | Response |
| --- | --- |
| CI pending, failed or mismatched | Check exact source and runtime workflow attempts and required jobs. Wait for canonical green evidence. |
| FAIL or NOT_OBSERVED | Inspect the named gate and producer. Restore the missing live evidence. For calendar, wait for a genuine scheduled cycle if the current one is absent. |
| Credential, boot, epoch or archive mismatch | Stop and reconcile identities against the reviewed journal, registry and store. Do not copy previous receipts. |
| Timeout, competing writer or interrupted worker | The transaction rolls back. The next complete observation can retry. Inspect the decision before any further action. |
| Human decision, conflicting history, open control or incomplete matrix | Stop for governance review. No manual database repair, override or fallback to an older green run. |

## Remaining release decisions

Keep [#613](https://github.com/kulvib/display-planiq/issues/613) and [#614](https://github.com/kulvib/display-planiq/issues/614) open. Record the deployed I667 commit, fresh gate and decision evidence, independent inventory and any deviations in the final audit. A separate reviewed catalog change and authorized promotion procedure are still required. The machine review has no apply mode. General distribution also requires the applicable direct upgrade certification. No pilot, reinstall, user impersonation or frontend acceptance screen is part of this procedure.
