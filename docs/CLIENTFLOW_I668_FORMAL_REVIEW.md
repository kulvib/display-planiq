# I668 · ClientFlow 1.4.23 / 1273 release review

See [I669 · Isolated compatibility and closed promotion](CLIENTFLOW_I669_CLOSED_PROMOTION.md) for the 1273 evidence, new archive protocol, separate operator decisions and restart procedure.

## Decision boundary

Viborg1 passed all 33 live checks on the I667 deployment. The backend recorded technical acceptance. The standard remains closed at 1255, revision 23. A closed 1273 catalog at revision 24 is a proposal. No ordinary distribution, change to release control, human attestation or deployment is approved here.

Follow the [release runbook](CLIENTFLOW_RELEASE_RUNBOOK.md) for source, build, approval, archive, registry, recovery and local pair pins, deployment and installation. Use the [33 gate inventory](PLANIQ_DISPLAY_69F_C_QUALIFICATION_GATES.md), [live browser procedure](CLIENTFLOW_LIVE_OPERATOR_BROWSER_OBSERVATION.md) and [I667 acceptance procedure](CLIENTFLOW_I667_MACHINE_ACCEPTANCE.md) before this review. The [compatibility policy](CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md) governs ordinary availability.

## Evidence at the handoff on 25 December 2026

All times below are CET. These observations refer to one client, Viborg1 (3). Preserve the distinction between the release source, live runtime and next review commit.

| Evidence | Observed result |
| --- | --- |
| [Build](https://github.com/kulvib/display-planiq/actions/runs/51423913734), [compatibility](https://github.com/kulvib/display-planiq/actions/runs/51429611562), [archive approval](https://github.com/kulvib/display-planiq/actions/runs/51433024595) | Source `d88c0ae268b7639a115a840b1d2f5734c349b564`. Bundle `7b32a40e82b6dcfa58de0d68cdaf8f8cf246141f01f043db960454495263fa6c`. 22 eligible predecessors prepared. |
| [#665](https://github.com/kulvib/display-planiq/pull/665), [main CI](https://github.com/kulvib/display-planiq/actions/runs/51774291625), [automatic admission](https://github.com/kulvib/display-planiq/actions/runs/51774930051) | Green on `08f6bbf1634016f9d401dcb08cd73be8811a21e5`. Render backend and frontend on this runtime. |
| [Keyless evidence](https://github.com/kulvib/display-planiq/actions/runs/51776176759) | Snapshot at 12:13:41 showed 28 PASS. Browser read receipt at 12:16:09. Render observed 31 PASS at 12:18:01. Control Room result at 12:22:50. Avoid diagnosing the later state from the earlier snapshot alone. |
| Live qualification | 12:24:57 and 13:14:44 showed 33 PASS, 0 FAIL, 0 NOT_OBSERVED. Includes authenticated recovery, server and local rollback and reinstalls, concurrent RD/Livestream and calendar. Planned sleep 24 December 22:00 and wake 25 December 09:00. Only the authenticated calendar evidence supplies actual event times. |
| Technical decision | At 12:25:42 Render logged `machine_technical_acceptance` with digest `445f4a3ad8af28c0afc08cb1334a9cbfa48eec319e097f7cdd4443a1237ba6c2`, 22 prepared sources and false direct certification, promotion and deployment flags. Verify the durable event again in the deployed runtime. |
| [Reconciliation 1](https://github.com/kulvib/display-planiq/actions/runs/51777054629) and [2](https://github.com/kulvib/display-planiq/actions/runs/51780554233) | Successful. No change of standard follows from a successful job. |

## Direct upgrade evidence

1. After PR CI, merge only by separate decision. Require exact green main push CI. Inspect [approved direct replay](../.github/workflows/release-approved-direct.yml). The workflow checks changes to its scope on main. For an unrelated commit or expired artifact, dispatch it on current main before reviewing that runtime. Skipped steps and older green attempts give no evidence. Check build admission, live qualification and reconciliation separately.
2. The [runner](../scripts/clientflow_approved_direct.py) reads the reviewed registry chain and security floor. It rechecks release, asset, tag, approval run, manifest, extracted source tree and TAR hashes for 1250–1252, 1254–1272 and final 1273. Archived qualification 1253 is excluded by policy. The 23 TARs total 5,244,825,600 bytes on a disposable runner. No extra Render or client packages. GitHub credentials stay in acquisition steps.
3. Each predecessor's Python and updater stage the final approved target, reject wrong hashes and wrong activation authority, preserve identity and high-water, exercise automatic recovery and complete a retry under a temporary root. The candidate matrix retains its unsigned rejection check. Host health and service management are simulated in replay. Review the per-source transactions in `approved-direct.json`. Actions retains the report for 30 days. The verifier checks the trusted workflow, attempt, successful steps, bound artifact name, digest metadata and expiry. It does not import an uploaded report into the backend.
4. The [reviewer](../scripts/clientflow_formal_review.py) independently verifies each original update using the signed order, immutable source and target, six chronological events and one Update credential. For the exercise, the retry must refer to the very same authenticated incoming recovery in the current 33 proofs. Count neither server nor local reinstalls as additional sources. For 1273 the reviewed recovery source is 1272. The closed catalog source 1255 cannot stand in for that source.
5. The report lists each path, retention, archive replay, live update and recovery separately. Missing live evidence remains visible under `missing_authenticated_sources` and `ordinary_distribution_blockers`. Even a complete replay cannot establish real host health, offline reconnect, mixed-version API and migration behavior, independent rollback coverage or fleet capacity. Require the remaining policy evidence and separate authority before ordinary distribution. Keep the three registered server packages (1255, 1272, 1273) and at most active plus two previous permanent local packages. Confirm actual local inventory independently before rotation.

## Verify the deployed decision and prepare the change

Deploy only after separate authorization. Verify both live Render SHAs against the reviewed main commit. The browser read verifies the frontend identity too. Keep 1273 installed. Wait for fresh runtime-bound evidence, all 33 checks and the matching I667 audit. Inspect the new decision digest. Never reuse the digest above for a different runtime.

In the backend Render shell use the service environment, local PostgreSQL socket and existing read-only GitHub access. No external report or client selector is accepted.

```bash
(
  set -eu
  cd /opt/display
  gosu display_app env DATABASE_URL='postgresql:///display?host=/run/display-postgres' \
    PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=30000 -c lock_timeout=2000' \
    HLS_BASE_DIR=/tmp/display-hls PYTHONPATH=/opt/display/backend:/opt/display \
    timeout -k 5s 150s python -B scripts/review_clientflow_managed_activation.py --formal-review
)
```

- A read-only review replays I667 in the same snapshot with secure artifact locking. It checks active administration, durable inventory, retention, closed control, quiescence and the approved replay. GitHub calls happen before locks. Missing, stale, conflicting or unbounded evidence denies review. Exit 3 reports identified blockers. Any other nonzero exit also stops the procedure. Investigate the original producer and rerun after it is healthy.
- For exit 0 check `closed_review_ready`, the technical decision, actual paths and every ordinary blocker. Repeat the read command replacing `--formal-review` with `--prepare-closed-change --expected-review-sha256 "$REVIEW" --expected-revision 24` after setting REVIEW to that exact review digest. It prints a proposed catalog and control for comparison. A changed scope, new attempt, stale observation, changed dependencies or mismatched digest requires a new review.
- Only a separately authorized operator may record review of that exact proposal. The distinct `--record-closed-review` mode requires both expected values and `--confirm-dependency-review` in a write-capable session as the service account. It locks clients and control, rechecks in a read-only exported snapshot and appends one critical `clientflow_closed_catalog_proposal_reviewed` audit. Repeating an identical review is idempotent. No human acceptance row, order, catalog, release control or policy is changed. No new polling or schema migration.
- Keep the live catalog and control paired. Never switch the Git selector in isolation. Startup verifies the catalog/control binding. An authorized transition must handle the old and new closed bindings, evidence and recovery together under the existing startup and promotion rules. The separate `--apply-promotion` path still requires its own genuine acceptance and reviewed catalog. Neither review event satisfies that requirement. Never synthesize an acceptance ID or open fleet, fresh install or cutover.

## Closure review

| Tracking item | Evidence and remaining work |
| --- | --- |
| [#613](https://github.com/kulvib/display-planiq/issues/613) | The five formerly absent checks are now included in the observed 33. Preserve actual frames, authenticated browser actions, concurrent native RD, Control Room, historical orders and the scheduled calendar cycle. Maintain the 30-second hidden and 180-second absolute stream limits. Verify the next deployed runtime afresh. |
| [#614](https://github.com/kulvib/display-planiq/issues/614) | Use the [documentation index](CLIENTFLOW_DOCUMENTATION_INDEX.md), [workflow inventory](GITHUB_WORKFLOWS.md) and the evidence above. Outstanding work includes review of actual archive results, live coverage gaps, authorized promotion, actual calendar timestamps and final deployed documentation audit. Neither issue is automatically closed here. |
