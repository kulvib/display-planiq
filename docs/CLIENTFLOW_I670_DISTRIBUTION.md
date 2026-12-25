# I670 · Qualification before ordinary distribution

## Scope and evidence

[I669](CLIENTFLOW_I669_CLOSED_PROMOTION.md) promoted 1.4.23 / 1273 as the closed standard at control revision 24. Registry transition revision 23 and the release source d88c0ae2 remain separate from the deployed application. The last review on main 96cbdaa8 measured all 33 gates for Viborg1. Every deployment needs a fresh observation. Keep #613 and #614 open pending their independent evidence.

| Area | Evidence and remaining boundary |
| --- | --- |
| A · Direct upgrades | Derive the denominator from the reviewed registry and security policy. Sequences 1250–1252 and 1254–1272 give 22 edges. A missing or revoked edge stops review. The [archive run](https://github.com/kulvib/display-planiq/actions/runs/51801164899) exercised isolated transactions. Only 1272 → 1273 had both authenticated original update and recovery on the client at review time. |
| B · Linux qualification | Use the separate networkless KVM runner below. No automatic CI guest provisioning or use of the physical client. |
| C · Interruption and recovery | Stop the historical staging worker after the durable write. Require the same operation to resume with unchanged identity and predecessor. Deny target health using a volatile systemd condition, verify rollback and high-water, retry through a new authenticated download, reboot and check active services. |
| D · 33 checks | Use the original gate names, exact runtime and release, and recomputed counters including calendar. Reject observations older than 120 seconds. Ordinary mode has a separate consistency contract requiring an independently approved revision. The deployed observer continues to require the closed state. No open-mode PASS has been established. |
| E · Update and rollback | Keep the existing superadministrator actions. Prefer verified Server bytes. Any missing or corrupt retained package blocks selection. Local is restricted to a non-retained version with matching authenticated inventory and local verification. Pair review, signing, selected activation, forward reinstall and final health remain separate requirements. |
| F · Fleet | Use existing authenticated claims with at most four active slots and 200 clients per order. A confirmed idempotent managed order can wait for an offline client. A 24-hour limit applies before slot acquisition. Recheck organization, approval, credential, presence, source, system work, capacity and retention under locks. Never time out an owned slot or infer success from reconnect. |
| G · Retention | Require the three exact server packages 1255, 1272 and 1273. Preserve the active local release and up to two previous releases, including rollback dependencies. Stop on overflow or ambiguity. Staging is transient. A review candidate gives no right to delete. Use existing reservation, archive and local integrity checks before cleanup. |
| H · Regression | Run the standard PR checks, including backend, frontend and scripts. Maintain the manifest. Recheck main CI before deployment, both runtime identities after deployment, and fresh signed and physical evidence before any separate distribution decision. |

## Read-only review on the deployed backend

Run once from the verified application commit as part of the existing operational review. The observer checks exact store bytes under the shared lock and reuses the same PostgreSQL read-only transaction. It performs no queue operations. The periodic observer and rollback checks share one inventory per transaction. The reporting cadence and 33 checks are unchanged.

```sh
cd /opt/display
gosu display_app env \
  DATABASE_URL='postgresql:///display?host=/run/display-postgres' \
  PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=30000 -c lock_timeout=2000' \
  HLS_BASE_DIR=/tmp/display-hls PYTHONPATH=/opt/display/backend:/opt/display \
  timeout -k 5s 170s python -B scripts/clientflow_qualification_runtime_observer.py --distribution-review
```

Exit 3 reports identified blockers, 1 means evidence was unavailable, 2 means invalid arguments. Even exit 0 grants no authority. Review each path, exact pair blockers, counts and both inventories. A repeated client, authenticated return or isolated test cannot fill another predecessor. Fleet counts are a conservative preview with no certified predecessor until ordinary certification. A signed browser receipt cannot establish update coverage.

## I671 · Preparation evidence at the reboot boundary

A verified transport and a completed predecessor transaction can still leave the target without a required preparation receipt. In [run 51801164899](https://github.com/kulvib/display-planiq/actions/runs/51801164899/job/160144494255), the approved archive replay checked the presence of the original runtime seal per source. Its isolated health call returns before live systemd and runtime-seal validation. All 22 passed that earlier protocol.

The read-only source audit now binds the transaction file of every predecessor and the consumer to [the reviewed snapshots](../backend/service1/clientflow_distribution_1273.json). The approved 1273 source [d88c0ae2](https://github.com/kulvib/display-planiq/blob/d88c0ae268b7639a115a840b1d2f5734c349b564/client/release/lib/clientflow_release/transaction.py) requires a seal at live health verification for sequences from 1258 onward. In disposable local state the actual consumer rejected a missing receipt with `seal_missing`, rejected a different receipt with `seal_mismatch` and accepted a matching test fixture. This checks the verifier independently of any claim about physical boot.

| Historical producer | Finding for 1273 | Action |
| --- | --- | --- |
| 1250, 1251, 1252, 1254 | No original `prepared_runtime_sha256` on normal staging | Stop before new ordinary admission or new VM execution. Retain all four in the denominator. |
| 1255 through 1272 | Normal staging writes the field | Check the actual digest before activation, across recovery and on reboot. Presence alone confers no PASS. |
| 1253 | Excluded by the original registry | No change to eligibility. |

Run `python -B scripts/audit_clientflow_distribution_seals.py` from a full local history at this checkout. For a shallow checkout use `--transactions DIR` with the exact transaction.py files named by sequence, e.g. 1250.py, from the immutable source commits. The audit verifies the pinned hashes and parses historical code without executing it. Exit 3 reports known incompatibilities. A new target, changed policy or missing input needs another review. The live read-only review includes the exact blocked sources and the fleet preview distinguishes them from missing ordinary certification. The order and reconnect guard does not interfere with an owned slot, machine exercise or recovery.

A remedy needs a reviewed direct path that derives the original receipt during verified preparation. Do not construct it from the installed tree, disable verification, silently remove sources or downgrade Viborg1. If immutable 1273 cannot satisfy this contract, resolve the release strategy separately before publication. No support exception is granted.

## Disposable lab

Use a dedicated non-root Linux x86-64 KVM account with QEMU and qemu-img installed, four or more logical CPUs and a private mode-0700 lab directory. Reserve 4 GiB guest RAM, over 6 GiB free scratch and enough space for the inputs. Keep the existing qualification VM, its credentials and Viborg1 untouched. Use only separately reviewed synthetic images. Never clone a field enrollment. No image, release, key or result belongs in Git.

1. For each unblocked source, prepare a powered-off Ubuntu 26.04 raw BIOS image with virtio disk, working systemd ClientFlow services and one approved predecessor installed at its original high-water. Require an empty stage, no installation in progress and a synthetic identity with client_id 424242. Use a lab-only enrollment with no production credentials. Include virtio serial, qemu_fw_cfg, OpenSSL and an operational local loopback. Keep the machine networkless.
2. Install this matching checkout read-only at /opt/clientflow-distribution-lab with its backend dependencies in venv. Include scripts, backend and client/release/lib. Install scripts/distribution-lab/clientflow-disposable-proof.service only inside that guest, enable it for multi-user.target and write the single line `isolated-424242` with a final newline to /etc/clientflow-disposable-lab. Leave /var/lib/clientflow-disposable-proof empty. Power off before capturing each image.
3. Store each image as RELEASE_ID.raw and the approved target as clientflow-1.4.23-seq-1273.tar. Use regular single-link files without group or public write. Independently review an images.json object mapping each unblocked full predecessor release ID to its lowercase raw image SHA-256. A single-source run takes a single-entry map. Protect the reviewed map independently from guest output.
4. Run from this checkout. Print the plan and inspect the host before execution. Host check exit 3 lists missing prerequisites. The runner schedules unblocked guests one at a time and includes every blocked source in its failure list. For a limited rerun supply `--source RELEASE_ID` and the matching one-entry map. The last command combines disjoint successful checkpoints against the reviewed map, with exit 3 for partial coverage. Even eighteen successful guests would leave four blockers. Keep the result files private.

```sh
umask 077
python -B scripts/clientflow_distribution_vm.py
python -B scripts/clientflow_distribution_vm.py --check-host
python -B scripts/clientflow_distribution_vm.py --lab "$LAB" --images "$MAP" --resume > matrix.json
python -B scripts/clientflow_distribution_vm.py --collect "$LAB"/results-v2/*.json --images "$MAP" > combined.json
```

Use the same checkout including backend/requirements.lock.txt on both sides. Protocol v2 binds runner inputs, edge, guest digest and request. With `--resume` each successful case is published once under results-v2 with owner-only permissions. Existing files are checked against the exact tool, source, target, security policy and reviewed image digest before launching another guest. A changed or duplicate result stops reuse. Preserve old evidence separately and use a clean private directory after changing inputs. These are local diagnostics and cannot authorize admission. Missing or rejected proofs inside a verified guest report only a bounded stage name. The host still enforces a timeout if the guest cannot establish the lab boundary.

Each case has a temporary overlay, read-only target, fresh request and local TLS authority. The guest uses the predecessor interpreter, transport and transaction library. The isolated authority has temporary synthetic credentials. Only the guest reboots. Missing services, missing proof, changed media, timeout or repeated evidence block completion. Preserve failed results during investigation. A digest and request binding make these results reproducible for review, without authenticating an untrusted guest as a field client.

## Stop conditions

Keep distribution, fresh installation and selected rollback closed while any required evidence is absent. In particular, the current one-exercise-per-target guard and three retained releases cannot independently qualify the other 21 historical paths on Viborg1. Do not reset the client or loosen those guards. Require separately reviewed evidence and authority before changing the protocol, signing pairs or exposing ordinary operation. Stop if a new observation regresses, including calendar, or the release, inventory or commit changes. No polling, paid workers, workflow dispatch or new database schema are required by this package.
