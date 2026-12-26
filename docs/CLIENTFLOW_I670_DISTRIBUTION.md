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
| 1250, 1251, 1252, 1254 | No original `prepared_runtime_sha256` on normal staging | Keep ordinary admission closed. Require assisted preparation inside the disposable lab. Retain all four in the denominator. |
| 1255 through 1272 | Normal staging writes the field | Check the actual digest before activation, across recovery and on reboot. Presence alone confers no PASS. |
| 1253 | Excluded by the original registry | No change to eligibility. |

Run `python -B scripts/audit_clientflow_distribution_seals.py` from a full local history at this checkout. For a shallow checkout use `--transactions DIR` with the exact transaction.py files named by sequence, e.g. 1250.py, from the immutable source commits. The audit verifies the pinned hashes and parses historical code without executing it. Exit 3 reports known incompatibilities. A new target, changed policy or missing input needs another review. The live read-only review includes the exact blocked sources and the fleet preview distinguishes them from missing ordinary certification. The order and reconnect guard does not interfere with an owned slot, machine exercise or recovery.

## I672 · Verified target preparation

For 1250, 1251, 1252 and 1254 the reviewed 1273 transaction stages the approved target once under the original coordinator binding. Require a clean destination, unchanged active predecessor, exact high-water, approved transaction bytes and matching release metadata. The predecessor then opens the same bundle and must report `already_staged`. Read the original seal through the real 1273 verifier before activation. Reject orphans, wrong operation IDs, stale binaries, altered bytes or a missing seal. Never backfill from an installed tree. The 18 newer sources keep their native path.

The read-only archive job reuses the four existing predecessor downloads and retrieves the final target once. After the credentialed step, each archive supplies its actual interpreter and updater in a temporary unprivileged layout. Only the initial active link and state are fixtures. Require wrong-hash rejection with no state changes, two idempotent opens, unchanged installed records and a rejected post-stage runtime mutation. This measures handoff and integrity. Real systemd, activation, recovery and boot require the disposable VM.

The guest invokes the reviewed preparation code with a separate interpreter. No live agent endpoint or remote privileged command is added. An immutable old client cannot receive this new code merely by changing backend policy. Delivery to such a client still needs an independently trusted, reviewed bootstrap and its own end-to-end qualification. Retain the ordinary order and reconnect guard. No ordinary support exception, intermediate release or downgrade is implied.

## I673 · Networkless Ubuntu archive reboot

The [archive reboot workflow](../.github/workflows/clientflow-lab-reboot.yml) uses standard public GitHub-hosted Linux runners only. There is no scheduled run, paid runner, external storage or connection to a client. GitHub [lists standard public runner capacity](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) and [does not guarantee nested virtualization](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners). Require an actual KVM device and API, memory, CPU and scratch checks at runtime. Missing capacity, a changed base or partial evidence blocks this exercise. Use the KVM group only inside the ephemeral job host. Recheck access after downloads and between guests. The guest process runs without sudo.

Each of the four lanes verifies the [dated Canonical Ubuntu 26.04 amd64 image](https://cloud-images.ubuntu.com/releases/resolute/release-20260927/SHA256SUMS) before QEMU inspects it. An independent GitHub read step retrieves only the approved target and that lane's predecessors. The reviewed source export and NoCloud seed contain no operator credentials. Each case gets private UEFI variable storage, a disposable writable overlay, a read-only seed containing the two approved TAR files and a new request. QEMU uses no NIC or writable host share. Start each lane with a single case. After a successful reboot, allow two independent guests only with four accessible CPUs, at least 11 GiB available memory and over 30 GiB free scratch. Destroy the overlay on exit. Never use a field disk or the browser VM.

The guest supervisor checks virtualization, OS, isolation, request and disk identities. An unprivileged user stages an archived predecessor in a private layout. Its initial active link and ID 424242 are fixtures. Exercise native or assisted staging, kill the staging worker at the durable boundary and require the original seal. The historical transaction renders real definitions with synthetic identifiers. A deliberately failed process probe triggers its automatic rollback, followed by an exact retry. After the Ubuntu guest reboots, use the installed target interpreter and original seal verifier. Require matching state, identity and seal, distinct boot IDs and a healthy target process.

Review all four lane summaries for the same commit, 22 unique source IDs, 4 assisted paths and 18 native paths. The sanitized ARCHIVE_REBOOT_OBSERVED records bind each result to its inputs. This protocol tests archive transactions across actual guest restarts. It does not exercise the enrolled ClientFlow service graph or issue authenticated backend orders. Its results cannot be collected as full guest proofs or change the 33 live checks. A failed lane or an absent observation cannot be counted. Run the independent enrolled lab below for full unit health and authenticated delivery.

## I674 · First installation and signed rollback

The 1273 source and the current catalog are separate contracts. The builder includes fresh-install support in a bundle. The live catalog, managed registry, control and maintenance checks still prevent fresh orders. Keep the approved TAR immutable. The new installer source requires a separately built and approved successor. The automatic build gate still requires an advanced identity on green main. With 1273 retained as a supported predecessor that successor would need to cover 23 source versions. Recompute the review from the registry before assigning a version.

Archive protocol v2 requires a rejection of an unsigned rollback through the installed target after every reboot. Check the original permit error and the unchanged link, history and coordinator. The separate CLI test uses a disposable signer with a fixture trust store and checks the consumed permit. Neither observation establishes an authorized Server or Local pair on an installed client.

In the 1272 case alone, a separate empty directory also receives the verified 1273 payload through the installer packaged from the review checkout. Rebuild that ZIP on both boots and compare the combined package and installation digest. The exercise issues a temporary release-bound capability and uses loopback TLS, a synthetic receipt and six domain identities. It requires a 503 at completion, retry without new authorities, refusal of activation while pending, a failed health check, return to pending and a second approval before healthy activation. Recheck the updater, credentials, required unit files, original seal, runtime and durable state after reboot. Missing or changed evidence fails the lane.

The test supplies a kiosk UID and a process fault in a private layout. It cannot certify the published installer ZIP, live enrollment endpoints, host package changes, desktop handoff, active system services or the full customer reboot sequence. The customer installation must use the final approved installer and normal backend approval with its own enrollment and no test overrides.

## I675 · Release review and stop conditions

The read-only distribution review now lists outstanding authenticated updates and recoveries independently. Compare the registry, security, catalog and compatibility review digests before comparing observations. Each edge must agree with the exact source and target. A closed report cannot authorize production. The next rotation preview protects the current target, live artifact dependencies and reviewed Server rollback destinations. If the oldest is protected, stop the next rotation. Never evict a different package to make space. A local first installation can have no previous version only when its sole record is active. Ambiguous inventories yield no cleanup candidates.

Before enabling ordinary orders require a separately reviewed release policy covering fresh installs, trusted delivery for the four assisted sources, the complete registered service exercise below, all required direct paths, signed Server and Local selections and forward reinstallation. Verify the three-package stores and startup recovery under the new policy. The closed qualification resolver currently requires an exact machine order. A fresh enrollment must get its own verified installation epoch and ordinary policy check before a fresh 33-gate observation can be accepted. Never synthesize a deployment or copy a closed observation to that epoch.

Keep Viborg1 unchanged through review. After green PR checks, authorized merge, green main checks and matched deployments, repeat the 33 checks on the existing installation. Require separate authorization before wiping or reinstalling. The new client must complete all checks again including a real scheduled sleep, wake and reboot cycle before public opening.

## Disposable lab with enrolled services

Use a dedicated non-root Linux x86-64 KVM account with QEMU and qemu-img installed, four or more logical CPUs and a private mode-0700 lab directory. Reserve 4 GiB guest RAM, over 6 GiB free scratch and enough space for the inputs. Keep the existing qualification VM, its credentials and Viborg1 untouched. Use only separately reviewed synthetic images. Never clone a field enrollment. No image, release, key or result belongs in Git.

1. For each of the 22 sources, prepare a powered-off Ubuntu 26.04 raw BIOS image with virtio disk, working systemd ClientFlow services and one approved predecessor installed at its original high-water. Require an empty stage, no installation in progress and a synthetic identity with client_id 424242. Use a lab-only enrollment with no production credentials. Include virtio serial, qemu_fw_cfg, OpenSSL and an operational local loopback. Keep the machine networkless.
2. Build the guest code TAR once from the reviewed commit using the export command below. Verify the commit and TAR digest independently before placing its contents read-only at /opt/clientflow-distribution-lab inside the synthetic image. Supply a separate venv there with compatible Python and dependencies from backend/requirements.lock.txt using an approved offline wheelhouse and hash checking. The export only contains committed source, reference data, the dependency lock and lab unit. It contains no virtual disk, interpreter, wheels or enrollment. Install scripts/distribution-lab/clientflow-disposable-proof.service only inside that guest, enable it for multi-user.target and write the single line `isolated-424242` with a final newline to /etc/clientflow-disposable-lab. Leave /var/lib/clientflow-disposable-proof empty. Power off before capturing each image.
3. Store each image as RELEASE_ID.raw and the approved target as clientflow-1.4.23-seq-1273.tar. Use regular single-link files without group or public write. Independently review an images.json object mapping each full predecessor release ID to its lowercase raw image SHA-256. A single-source run takes a single-entry map. Protect the reviewed map independently from guest output.
4. Run from this checkout. Print the plan and inspect the host before execution. Host check exit 3 lists missing prerequisites. The read-only preflight checks the private directory, host capacity, exact target and reviewed image bytes before guest execution. Resolve missing and invalid inputs first. Execution verifies the inputs again. The runner schedules guests one at a time. For a limited rerun supply `--source RELEASE_ID` and the matching one-entry map. The last command combines disjoint successful checkpoints against the reviewed map, with exit 3 for partial coverage. An 18-source native-only inventory leaves four missing cases. Keep the result files private.

```sh
umask 077
python -B scripts/clientflow_distribution_vm.py
python -B scripts/clientflow_distribution_vm.py --check-host
python -IB scripts/prepare_clientflow_distribution_lab.py --output "$LAB/guest.tar"
python -B scripts/clientflow_distribution_vm.py --preflight --lab "$LAB" --images "$MAP"
python -B scripts/clientflow_distribution_vm.py --lab "$LAB" --images "$MAP" --resume > matrix.json
python -B scripts/clientflow_distribution_vm.py --collect "$LAB"/results-v4/*.json --images "$MAP" > combined.json
```

Use the same checkout including backend/requirements.lock.txt on both sides. Protocol v4 binds the preparation method, runner inputs, edge, guest digest and request. With `--resume` each successful case is published once under results-v4 with owner-only permissions. Existing files are checked against the exact tool, source, target, security policy and reviewed image digest before launching another guest. A changed or duplicate result stops reuse. Preserve old evidence separately and use a clean private directory after changing inputs. Even a complete matrix identifies assisted cases separately and keeps direct_forward_certified and counts_as_live false. These are local diagnostics and cannot authorize admission. Missing or rejected proofs inside a verified guest report only a bounded stage name. The host still enforces a timeout if the guest cannot establish the lab boundary.

The runner now compares the complete required service and socket definitions after source health, interruption, restoration, target health and reboot. The six credential IDs must remain bound to the same enrollment in every phase. Only counts and digests leave the guest. Earlier checkpoints do not satisfy these checks.

Each case has a temporary overlay, read-only target, fresh request and local TLS authority. The guest uses the predecessor interpreter, transport and transaction library. The isolated authority has temporary synthetic credentials. Only the guest reboots. Missing services, missing proof, changed media, timeout or repeated evidence block completion. Preserve failed results during investigation. A digest and request binding make these results reproducible for review, without authenticating an untrusted guest as a field client.

## Stop conditions

Keep distribution, fresh installation and selected rollback closed while any required evidence is absent. In particular, the current one-exercise-per-target guard and three retained releases cannot independently qualify the other 21 historical paths on Viborg1. Do not reset the client or loosen those guards. Require separately reviewed evidence and authority before changing the protocol, signing pairs or exposing ordinary operation. Stop if a new observation regresses, including calendar, or the release, inventory or commit changes. No polling, paid workers, workflow dispatch or new database schema are required by this package.

## I676 · PR candidate and independent fresh enrollment

The 1.4.24 / 1274 source includes the resumable installer fix. Revision 24 and the approved 1273 target remain unchanged. The four public archive jobs reuse the verified 1273 platform files. Each job checks every input against the platform lock, rebuilds the wheel and installer at the PR merge commit and creates a short-lived CI-only envelope. No build output is uploaded. Compare all four PR_CANDIDATE_LANE records. Require identical commit, candidate and envelope hashes, 23 distinct PR_ARCHIVE_PAIR successes from 1250 through 1273 excluding archived 1253, and one packaged installation observation. Reject partial or mixed runs.

These transactions exercise old interpreters, unsigned and digest rejection, staging, failure recovery and retry with simulated service control. The separate packaged installer uses temporary loopback enrollment, credential persistence and activation retry. The 22 real Ubuntu reboot cases still target approved 1273. Keep the four pre-seal histories separate. Repeat against the official build after green main CI. Require the registered desktop matrix and separate pair approvals before authorizing any operation.

The distribution review distinguishes ordinary Server and Local pair approvals from machine exercises. A future fresh-install projection must separately match the reviewed catalog digest, target snapshot, registry, security policy and control revision. No comparison can turn on the maintenance, signing or distribution switches.

After an ordinary installation and client approval, before any subsequent deployment, run the observer in the same read-only backend environment with the newly assigned numeric client ID.

```sh
python -B scripts/clientflow_qualification_runtime_observer.py --fresh-review "$NEW_CLIENT_ID"
```

A matching result emits a new epoch digest and exits 3 with zero inherited checks. Exit 1 indicates missing or inconsistent evidence. This verifies the completed receipt, token, two audit events, original six domain identities, encryption and update credentials. It does not prove runtime health. Keep the digest separate from closed machine reports. The ordinary qualification observer must still independently establish all 33 checks on the new installation, including scheduled sleep, wake and reboot. Never substitute this identity check for the scheduled cycle.

## I677 · Domain agents and rollback preparation

PR lane 2 uses one additional Ubuntu cloud guest with no network adapter. Its two boots and enrollment are separate from the 22 historical reboot exercises. The test persists six credentials from an isolated HTTPS claim and retries a failed completion. It stages the approved 1273 source and PR-only 1274 package, switches the disposable service fixture and starts the release-owned systemd units. Each of the six agents must submit its own token request over TLS on both versions and after reboot. The fixture returns 503 and grants no command access. Verify all 13 socket paths, all unit states, fresh process invocations, a targeted status-agent restart, the identity, the unchanged local inventory and both runtime seals.

Require exactly one PR_DOMAIN_REBOOT and one PR_ROLLBACK_PREPARATION in the same successful run as the I676 records. Check the service target against the common PR envelope and commit. Compare the local and independently reconstructed Server manifest and source-tree digests against the approved 1273 archive reference. Lane 3 uses an offline file transport and discards the reconstructed runtime after verification. Reject any discrepancy, incomplete boot sequence, replayed receipt or changed inventory.

This fixture exercises a service subset. It does not execute the full activation transaction, qualify a GNOME desktop, prove Server delivery, authorize a downgrade or grant production approval. Keep the full enrolled desktop matrix, signed rollback and physical qualification independent.

## I678 · Signed lifecycle, artifact delivery, recovery and desktop checks

Use a single successful PR merge preview for all four exercises. No release catalog, live key, startup policy or physical client changes are part of the exercise.

* Lane 3 performs an independent 1270 installation and advances through 1273 to a disposable 1274 package. The isolated Git checkout differs only in the public test trust document. It has no remote after checkout. The private key stays in the temporary workspace and never enters a package. Reject a signing fixture identical to the PR candidate. The normal verifier, stable dispatcher integrity check, preparation, publication, transaction, acknowledgement, cleanup and forward reinstallation run with a synthetic control plane and non-host systemd boundary. Check the actual runtime interpreter, identity, preserved high-water and three local packages. Each signed Server (1273) and Local (1270) cycle stops at six durable boundaries. Require one Server download, no Local download, distinct closures, rejection of wrong-purpose and consumed permits, and signed forward return to 1274.
* Archive protocol v3 obtains the preparer for 1250, 1251, 1252 and 1254 from the verified target archive. The isolated worker imports release modules from that extraction only. The supervisor checks the pinned transaction digest, installation claim, original staging seal, retry, and reboot. No live bootstrap mechanism or deployment of new code to an immutable old client is implied.
* The domain service fixture v2 stops the required status agent, restores the six previous agents and 13 sockets, then retries the candidate with new process identities. Require new per-domain requests, unchanged enrollment, verified seals and a real second boot. This exercises the service subset separately from the transaction process tests.
* The existing Ubuntu capability job launches the actual preactivation GTK4 application twice on a private GNOME Shell Wayland display. It checks Mutter output, status refresh, calendar rows, disabled controls and resistance to window closure. This is separate from signed and registered VM tests.

Collect the JSON values after each log marker into arrays keyed by PR_CANDIDATE_LANE, PR_ARCHIVE_PAIR, PR_DOMAIN_REBOOT, ARCHIVE_REBOOT_OBSERVED, PR_ROLLBACK_PREPARATION, PR_SIGNED_CYCLE and PR_GNOME_GUI. Run the following from the reviewed checkout. Check run identity, job conclusions and the merge SHA independently on GitHub. The offline consistency checker cannot authenticate the origin of log text.

```sh
python -IB scripts/review_clientflow_lab.py --commit "$PR_MERGE_SHA" < records.json
```

Continue to require the complete registered desktop matrix on reviewed images, trusted delivery to installed older clients, official release bytes and policy approval, signed operations through the ordinary backend, and new physical evidence after an ordinary installation. The lab records never confer an ordinary operation or any of the 33 physical checks.

## I679 · Registered Wayland checks during service recovery

The PR service guest (protocol v3, lane 2) uses the same pinned Ubuntu image and read-only NoCloud seed. Before downloading releases the nonroot runner extracts the image's dpkg status without mounting its filesystem. APT resolves GNOME Shell, GTK and their dependencies against that state with normal repository authentication. Only the bounded package set goes onto the ISO. Its digest is printed as PR_GNOME_MEDIA and bound to the VM request. The networkless guest checks that digest before offline installation. Packages follow signed Ubuntu indexes and can vary across runs. They are never ClientFlow release inputs.

The guest launches the active release's GTK application as the kiosk account on a private headless Mutter display at 1920×1080. Require visible surfaces, refresh after a close request, calendar rows, correct identity, version and sequence, six unchanged service invocations and 13 sockets. Check 1273, 1274, recovered 1273, retried 1274 and 1274 after an actual reboot. Enrollment is synthetic. The token endpoint deliberately returns 503. On 1274 an active status service alone must leave backend contact pending. The GUI checks the last successful status timestamp and client ID without extra requests.

Use the I678 collection command with fresh records. Compare the lane 2 media digest with the review output. Require the exact closed catalog and registry, three retained IDs, no reviewed Server or Local pairs, and the five registered launches. A media mismatch, missing boot or changed approval policy invalidates this review.

This is a registered service subset on a virtual monitor. It cannot certify graphical login, the complete service graph, token grants or authorized production activation. The 22 full desktop cases, older-client delivery, canonical artifact and rollback pair approvals, ordinary backend lifecycle, and independent physical qualification remain separate requirements. Keep fresh install and distribution closed.

The media includes the release's declared host packages. On each switch start the actual Remote Desktop capture socket and helper with its platform prerequisite. A 503 before authentication on an idle candidate must not activate a capture helper through cleanup. Existing sessions still require cleanup and failed local cleanup is logged. An agent restart outside the prescribed status restart continues to fail the exercise.

## I680 — registered activation, post-boot recovery and authenticated archive delivery

On PRs, each runner now uses its one reviewed pre-seal predecessor (1250, 1251, 1252 or 1254) to fetch the exact approved 1273 bytes from a disposable HTTPS authority. The verified source interpreter and updater exchange a proof-of-possession token for a download ticket. Require one successful transfer, a 403 with no bytes on reuse, the reviewed size and digest, four distinct credential fingerprints and a matching deployment ID, edge and commit. The guest consumes the downloaded file. Only the pinned target transaction prepares these four upgrades. This proves an isolated transport path, not field availability of the preparer.

Lane 2 supersedes the v3 service exercise. Resolve the GNOME, GDM, PAM and locked browser dependencies against the guest package state. Only Ubuntu dependencies go into the desktop media. The release supplies the browser. The disposable VM has no network interface except loopback. A PAM service owns tty7 instead of the default display manager. Require a local unlocked Wayland session on seat0, a live GUI owned by the display service and the separate GTK checks.

For protocol v4, require one synthetic enrollment, a denied activation with unchanged state, one approved first activation and zero subsequent runtime token grants. Use the actual systemd transaction and health checks for 14 required services and 13 sockets. Verify 1273 → PR-only 1274, a status-agent restart, reboot, a stopped status agent detected by the health gate, post-boot recovery to 1273, retry to 1274 and another reboot. Check all six launches, unchanged registration, prepared seals, retained source and deployment ownership. The combined review requires 47 distinct boot IDs and all 22 archive receipts from the same commit.

This exercise does not cover the public installer from online preclaim through graphical login, a production enrollment or an end-to-end live backend. The 22 archive guests do not represent 22 registered desktops. Keep the independent full-image matrix, official build, authorized rollback pairs, fresh-install and distribution policies and 33 physical checks separate. No VM receipt can authorize publication or count as physical evidence.

## I681 — customer activation and retained delivery

* **A–B.** Lane 3 adds a second registered VM. Its input is a disposable factory handoff. Run the unchanged customer launcher in a terminal, with an isolated NetworkManager link, a signed offline APT index and the embedded installer. QEMU still has no NIC. The guest resolves the backend name to its own loopback server and trusts an ephemeral CA inside the guest only. FastAPI uses the normal enrollment, artifact, readiness, token and approval handlers with SQLite, a test administrator and one CI-only catalog binding. First require the shipping gate to reject installation. The lab catalog cannot authorize a production release. Prove a 409 before readiness, six pending denials, GDM Wayland login, six accepted identities, automatic activation, final reboot, cleanup, lockdown and browser acceptance. The disposable organization uses 00:00–23:59 opening hours every day. Require both the calendar response and the HTTPS screen on the final boot. Use baseline amd64 media and a host-constrained Chrome CA policy for this guest only. Post-reboot process acceptance uses the same installed Chrome version and fenced profile as the runtime. Never log the interactive transcript or API secrets.
* **C.** Archive protocol v4 replaces the two-field identity fixture with a disposable TLS claim and six persisted domain credentials plus update identity. Require 22 unique registration digests preserved through interruption, recovery, retry and reboot. These guests still simulate unit health. Only the two dedicated desktop guests run systemd health checks.
* **D.** Keep all original direct tests. Additionally exercise 1250, 1251, 1252 and 1254 through retained 1255 to 1273, using both installed generations of transaction code in the same private layout. Each hop requires an independent authenticated transfer. Never manufacture a missing preparation seal. Check the original seal written by 1255 for 1273. No new release or fourth permanent slot is needed. The route planner cannot grant the missing revision-specific transitions. Runtime admission remains closed until separate release and deployment review.
* **E–F.** Include PR_RETAINED_ROUTE and PR_CUSTOMER_REBOOT in the offline review. Require 50 distinct boots, the same merge preview, exact registration and guest kit bindings and the same PR candidate for both desktop VMs. The projected three slots (1255, 1273, 1274) and Server/Local pair fingerprints are review data only. Do not delete 1272 or authorize any pair from this output. Open production requires a canonical build, reviewed policy and storage transition, the full registered desktop matrix and independent live qualification.

## I682 — Registered archive paths and rotation

On a candidate PR, each of the 22 existing archive VMs also runs a separate
root-owned systemd installation. The unprivileged archive replay still tests
the historical transaction and interruption. Its simulated health result
cannot stand in for the service installation. The second installation uses
the reviewed transaction code and original bundles in an isolated Ubuntu
guest, a synthetic registration, a single disposable approval, no continuing
token grants and a virtual GNOME Wayland seat. Check active release, exact
installed history, high-water mark, 14 services, 10–13 sockets, six domain
requests and the display service's GUI process on every stop and after reboot.

Releases 1250–1255 (excluding 1253) block Remote Desktop startup on the
first online status PUT. The loopback server accepts one boot-bound, single-use
status token per such start, including the four intermediate stops. These nine
acknowledgments are not desktop sessions. There is no remote-control grant.
An agent restart, replay or missing acknowledgment fails the check.

The 18 direct and four two-leg paths give 26 transitions and 70 observations.
The four pre-seal predecessors must use separate operation IDs via 1255.
Recompute the next step from settled state. No pre-pruning, partial path or
automatic second deployment is allowed. The retained transfer exercise
and guest service installation share operation IDs and verified bundle
identities. The guest uses offline media. It does not receive a field order.
Review the complete record set with scripts/review_clientflow_lab.py against
one exact merge preview. Reject v4-only records, missing paths, reused IDs,
unrelated transfers, substituted media or mixed commits.

Protect the 1255 bridge in both the closed successor plan from 1273 and its
live dependency recheck. An additional protected 1272 blocks rotation.
Server wins for a retained target. A missing Server artifact cannot authorize
a Local order. The exact immutable pair must independently be reviewed for
the chosen transport. Both production pair sets remain empty. A 1274 PR build
cannot authorize publication, deletion, installation, rollback, direct
certification, live evidence or production opening. The customer VM still
tests the shipping denial before exercising its CI-only catalog.
