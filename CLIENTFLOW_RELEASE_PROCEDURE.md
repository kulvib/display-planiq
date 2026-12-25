# ClientFlow canonical release procedure

See [I668 · Formal release review](docs/CLIENTFLOW_I668_FORMAL_REVIEW.md) for the 1273 technical decision, approved archive replay and remaining distribution requirements.

[I667 · Machine acceptance and closed promotion review](docs/CLIENTFLOW_I667_MACHINE_ACCEPTANCE.md) — Use the technical decision and read-only review after all 33 live checks. Promotion still requires separate authority.

This procedure records the v2 release contract and historical transition details. For all future releases, the binding [ClientFlow release compatibility and operations policy](docs/CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md) applies. Every new release must prove direct compatibility with all supported installed sources before ordinary release approval; older examples do not grant current authority or override that requirement. Existing executable safety gates remain in force until replaced by reviewed implementation.

For the current ordered engineering workflow, complete workflow inventory, rerun rules, stop criteria and latest dated checkpoint, start with the [ClientFlow release runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md). Historical examples below must not override that runbook or the mandatory compatibility policy.

## 1. Inputs

Canonical source:

- `client/VERSION`
- `client/release/release-input.json`
- `client/runtime/`
- `client/systemd/`
- `client/sysusers.d/`
- `client/tmpfiles.d/`
- `client/config-examples/`
- `client/libexec/`
- `client/release/lib/clientflow_release/`

Offline runtime inputs are supplied separately through `--runtime-inputs`. They must contain the validated Python runtime and dependency wheelhouse. The ClientFlow runtime wheel itself is always rebuilt from `client/runtime/`; a supplied stale ClientFlow wheel is removed before packaging.

### Refreshing the bundled Python runtime

A Python patch upgrade is a physical runtime-input change, not a version-string edit. `client/runtime-artifacts.lock.json` is historical 1.2.0 evidence and is never rewritten to represent the current runtime; the active source-independent runtime authority is `client/release/runtime-platform-inputs.lock.json`.

An installed ClientFlow updater validates an incoming bundle with the release-format/runtime-preparation code embedded in the **currently promoted** release. Therefore that promoted release must already understand the next compatible runtime patch before the runtime itself is changed. The promoted 1.3.26/1227 release is exact-Python-3.13.14-only. The originally prepared 1.3.27/1228 bridge was security-rejected before catalog promotion after CVE-2026-101918 affected its embedded PyJWT. Replacement 1.3.28/1229 is therefore the compatibility bridge and must itself remain on Python 3.13.14 while carrying patched PyJWT `2.15.1`. The bridge accepts Python 3.13 maintenance-patch manifests from patch 14 onward, while binding the runtime archive root, executed interpreter version and `release-ready.json` value to the exact `manifest["runtime"]["python"]`. Major/minor drift remains fail-closed. Only a later release, after 1.3.28/1229 has been approved, published, promoted and update-tested, may move the active runtime lock to Python 3.13.15.

Before that later runtime change, run `.github/workflows/python-runtime-input-build.yml` on the exact green `main` SHA. The workflow runs on Ubuntu 26.04/amd64, installs the exact candidate CPython version through the SHA-pinned `actions/setup-python` action, and invokes `scripts/build_clientflow_python_runtime_input.py` twice from the same installed runtime. The builder dereferences only source-internal links, rejects links escaping the runtime root and special files, removes volatile Python bytecode caches, normalizes TAR ownership/modes/mtime, executes the extracted runtime with an isolated environment, and requires the relocated `sys.prefix`, executable and Python version to match the candidate. Both builds must be byte-identical.

The workflow uploads `python-runtime-amd64.tar` plus a manifest containing the candidate size and SHA-256. That artifact is **candidate input only**: the workflow has read-only repository permissions and cannot change runtime locks, release identity, transport authority or the runtime catalog. A follow-up reviewed change in the later runtime-upgrade release must copy the measured size/SHA-256 into the active runtime-platform lock and update every active Python-version contract before that release is source-frozen. A candidate generated before the bridge release is useful evidence only and must not be treated as release authority for a later source SHA.

`client/VERSION` is the only manually maintained product-version value. The runtime wheel derives its PEP 621 version dynamically from that same authority, while `release_sequence` remains the separate monotonic anti-rollback identity component. Together they produce `clientflow-<version>-seq-<release_sequence>`. Active release commands in this procedure must derive or receive that exact identity; they must not copy a previous release's version, sequence or installer filename.

Source/build identity and runtime selection are intentionally separate release gates. During a release transition the source identity may move ahead **before** the runtime catalog does. The catalog must continue selecting the last physically published approved release until the new approved bundle has been materialized in the immutable 51M store. The `1.3.1/1202` transition from `1.3.0/1201` is a historical example of this staged promotion state, not an active selector instruction.

## 2. Build one canonical reproducible release candidate

Release candidates are produced by `.github/workflows/release-build.yml`, not on a ClientFlow kiosk and not from an arbitrary developer worktree. The workflow is a **build-only** authority: it can produce an unapproved candidate but cannot approve or publish a release. The automatic dispatcher starts this same workflow after green canonical main CI; explicit dispatch remains an engineering recovery mechanism.

The dispatch requires:

- `expected_source_sha`: the exact 40-character commit SHA. It must equal the workflow-dispatch SHA.
- `runtime_inputs_url`: a public HTTPS transport URL for a plain TAR containing the platform runtime inputs. The URL is transport only and is not an authority.
- `runtime_inputs_sha256`: the exact SHA-256 of that transport TAR.

The platform artifacts inside the transport TAR must match `client/release/runtime-platform-inputs.lock.json` byte-for-byte. That repo lock contains only source-independent platform bytes (`python-runtime-amd64.tar` plus third-party wheels); `clientflow_runtime-*.whl` is forbidden and is always rebuilt from the exact source commit.

The transport TAR itself is produced with the repository's canonical deterministic transport builder rather than an ad-hoc `tar` invocation:

```bash
python scripts/build_clientflow_runtime_input_transport.py \
  --input-dir /path/to/verified/platform-inputs \
  --output /path/to/clientflow-runtime-inputs-python-3.13.14-amd64.tar
```

The input directory must contain exactly `python-runtime-amd64.tar` and the locked third-party wheels under `wheelhouse/`. The builder opens each source artifact with no-follow semantics, verifies size/SHA-256 against the repo lock, writes a deterministic USTAR archive with normalized ownership/mode/mtime metadata, re-verifies every member in the completed TAR, and uses no-replace publication for the output path. Two builds from the same locked bytes must therefore produce the same transport SHA-256. The resulting TAR may be hosted on any ordinary public HTTPS asset service (for example a repository release asset); the hosting location is transport only because the workflow independently requires both the exact outer TAR SHA-256 and every repo-locked inner artifact hash/size.

The canonical transport workflow also binds its published transport identity to the exact source authority. Its no-replace prerelease tag is `runtime-inputs-<SEQUENCE>-<FULL_SOURCE_SHA>-transport`, and the asset filename carries the same full source SHA. A source re-freeze can therefore publish a new auditable transport for the same staged sequence without deleting, replacing or ambiguously reusing an older transport. Use an exact recorded transport URL and SHA-256. A previously verified transport may be reused when its source-independent platform lock is byte-identical; the build still downloads and independently verifies every locked byte. Automatic reuse is restricted to the repository-owned `client/release/automatic-build-transport.json` binding. If the lock changes, stop until a new independently verified transport binding is reviewed.

Before building, the workflow:

1. checks out exactly `expected_source_sha` with persisted Git credentials disabled;
2. requires the dispatched workflow SHA and checkout HEAD to equal that SHA and the worktree to be clean;
3. queries GitHub Actions read-only and requires a successful canonical `CI` **push** run for the same SHA and branch;
4. fetches the runtime-input transport over HTTPS, verifies its outer SHA-256, and materializes only the exact regular files declared by the repo lock;
5. pins Python `3.13.14`, pip `26.1.2` and setuptools `83.0.0`; setuptools is installed from `client/release/release-build-requirements.lock.txt` with `--require-hashes --only-binary=:all:`.

Two independent GitHub-hosted runners then build the same commit with the commit timestamp as `SOURCE_DATE_EPOCH`. A third job downloads both outputs and requires byte-identical candidate bundle, embedded/loose installer, payload, candidate manifest and checksum file. It also verifies manifest source provenance and writes `REPRODUCIBILITY.json`. Only after this comparison is one **unapproved reproducible handoff** uploaded as a workflow artifact. GitHub build provenance attestation is supplemental evidence; it does not replace ClientFlow approval.

The canonical handoff artifact is named:

```text
clientflow-reproducible-unapproved-<FULL_SOURCE_SHA>
```

Download that artifact from the successful release-build workflow. Its candidate remains `deployable: false`. Record the exact candidate and embedded fresh-installer SHA-256 values from `REPRODUCIBILITY.json` / `SHA256SUMS`; those exact values are inputs to the separate approval gate.

For local development only, `scripts/build_clientflow_release.py` remains available, but it fails unless the exact release-build toolchain is installed and its output is **not** a canonical release handoff unless it has passed the two-runner workflow gate above.

## 3. Approve one exact candidate

Approval uses no release signing key. It is an explicit gate bound to the exact reproducible candidate hash, exact source commit and an approval reference. Use the exact candidate pathname from the reproducible handoff; do not reconstruct its release identity from an older example:

```bash
CANDIDATE_BUNDLE="/path/to/exact-reproducible-candidate.tar"
APPROVED_BUNDLE="/path/to/approved-output.tar"

python scripts/approve_clientflow_release.py \
  "$CANDIDATE_BUNDLE" \
  --output "$APPROVED_BUNDLE" \
  --expected-candidate-sha256 <EXACT_CANDIDATE_SHA256> \
  --expected-installer-sha256 <EXACT_INSTALLER_SHA256> \
  --expected-source-commit <FULL_40_CHARACTER_GIT_SHA> \
  --approval-reference <CHANGE_OR_RELEASE_REFERENCE> \
  --approve-release
```

Only the approved output may have `deployable: true`. The approval gate opens the candidate once with no-follow semantics and keeps that exact file identity pinned while whole-bundle SHA-256, manifest/payload, the embedded fresh-installer member, runtime preflight and promotion are evaluated. Replacing the candidate pathname during approval cannot change the bytes being approved. Schema 8 requires the fresh installer to be physically embedded in the same bundle and to match the exact `fresh_installer` descriptor.

Record the SHA-256 of the approved bundle. That hash is the external trust anchor for the physical handoff.

## 4. Publish approved bytes before runtime-catalog promotion

Publication is deliberately bound to the exact source/build identity from `client/VERSION` and `client/release/release-input.json`, **not** to the runtime selection catalog. This removes the circular dependency where a release had to become selectable before its approved bytes could exist in the backend artifact store.

From the running backend service context where `/var/data/clientflow-release-artifacts/store` is mounted, publish the exact approved bundle:

```bash
APPROVED_BUNDLE="/path/to/exact-approved-bundle.tar"

python scripts/publish_clientflow_release.py \
  "$APPROVED_BUNDLE" \
  --artifact-dir /var/data/clientflow-release-artifacts/store \
  --expected-bundle-sha256 <APPROVED_BUNDLE_SHA256> \
  --expected-approval-reference <CHANGE_OR_RELEASE_REFERENCE> \
  --expected-source-commit <FULL_40_CHARACTER_GIT_SHA> \
  --publish-release
```

The publication gate verifies the approved bundle against the current source checkout's exact source/build identity, the supplied whole-bundle SHA-256, approval reference and source commit, then atomically no-replace publishes `<release-id>.tar`. The old catalog remains active throughout this step.

Only after the immutable store has been independently re-read and verified to contain those exact approved bytes may a **separate catalog-promotion change** move `catalog_sequence`, `latest_stable`, `default_install_version` and the single selectable release to that exact published release. That promotion is the point at which fresh-install authorizations may begin selecting the new release.

The canonical USB/customer fresh-install path cannot execute a normal release candidate with `deployable: false`: the fresh installer deliberately requires a deployable approved bundle, and the backend enrollment path selects only the catalog-authorized immutable release. Therefore physical acceptance of the **normal USB/operator flow** occurs after exact-byte approval, immutable publication, catalog promotion and backend redeploy. Approval/publication/promotion are release-mechanics gates, not a claim that physical acceptance has passed. If the promoted release fails physical acceptance, that release remains a documented acceptance failure; its approved/published bytes are immutable and the repair must receive a new source/build identity. Do not create a bypass that relaxes `deployable`, manifest, catalog or enrollment authority merely to test pre-approval candidate bytes.

The approved `1.3.0/1201` source predates the privileged update-controller: its updater host stops at verified/staged state and its installed updater unit has no controller handoff. Therefore the `1.3.1/1202` catalog entry must **not** claim in-place compatibility from `1.3.0`; its minimum current version must be `1.3.1`. The first canonical in-place update proof is from a fresh-installed `1.3.1` client to a later release whose policy explicitly accepts `1.3.1`.

Do not merge catalog promotion before publication. A selected release with no matching immutable artifact, or a compatibility range that claims an unavailable bootstrap path, is a release-chain failure.

### Canonical customer fresh-install path (legacy 1.1.19 operator flow, V2 trust boundary)

The normal preparation media exposes the repo-owned two-phase operator flow rather than a release selector. USB preflight verifies its own repo-owned bootstrap payload and creates **01 Klient klargøring**. Phase 1 is the trusted office/factory boundary: it establishes connectivity, confirms the client name, creates the canonical `clientflow-kiosk` and `cfadmin` accounts, reads the `cfadmin` password directly from the controlling TTY without persisting it, configures GDM autologin to kiosk, creates **02 Aktiver ClientFlow** on the kiosk desktop, and grants kiosk only a temporary `sudo -n` capability for the SHA-256-bound root-owned customer activation helper with no arguments. Before the confirmed reboot, all saved WiFi/Ethernet/GSM/CDMA/VPN/WireGuard NetworkManager profiles are removed and the complete shipping handoff is validated fail-closed. Release selection, enrollment authority, client secrets and runtime activation still do not happen in phase 1.

The resulting post-`01` state is the customer shipping state: the temporary Ubuntu installer identity is no longer the graphical login, office network profiles are gone, and the customer neither knows nor enters a Linux administrator password. The canonical fresh installer accepts the two preprovisioned human accounts only when `/var/lib/clientflow-bootstrap/factory-state.json` is root-owned/private, schema 2, `handoff_ready=true`, matches the explicit client name and canonical account names, and the account contract is revalidated. Other existing ClientFlow traces still fail closed.

At the customer, the operator opens **02 Aktiver ClientFlow** once. The visible order is customer network, client identity/locality, then the formatted `CF-____-____-____` code. The helper exchanges that code with `/api/enrollment/fresh-install-bootstrap`, receives the token's durable creation-time exact-release binding plus signed authorization internally, downloads only `/api/enrollment/fresh-install-artifact`, verifies exact approved whole-bundle SHA-256/size and the embedded installer, and passes the code + authorization directly to the consuming installer over stdin. There is no `latest`/`stable` release authority on the USB media and the authorization is never displayed or persisted.

A definite pre-commit first-claim HTTP 4xx is surfaced by the canonical installer as an explicit `first_claim_rejected` result after its minimal local preclaim state has been removed; the customer wrapper then keeps name/locality and asks only for a new CF-code. Ambiguous transport/5xx outcomes remain resumable because the backend may already have committed the receipt. For that case the already verified exact approved bundle is retained root-only as `/var/lib/clientflow-bootstrap/pending-approved-bundle.tar`; reopening **02 Aktiver ClientFlow** resumes the same install ID/release binding without asking for a consumed one-time code. The cached artifact is removed as soon as durable `pending_manual_activation` has been reached.

After durable `pending_manual_activation`, the helper first removes the temporary customer-activation sudoers capability, first-login trust helper and installation desktop icon, then materializes the minimum GDM/AccountsService kiosk-login baseline from the immutable staged runtime, installs a temporary `clientflow-preactivation-gui.service`, enables the narrow `clientflow-first-activation.service` waiter and offers the second legacy-style confirmed reboot. The client is still backend-pending and no ClientFlow runtime domain is activated. After reboot the temporary service execs the exact staged release's existing local GUI as `clientflow-kiosk` in explicit status-only mode: it shows the legacy layout with `Registreret – afventer godkendelse`, has Start/Stop kiosk disabled, exposes no administrator-switch action and starts none of Display/Calendar/Terminal/Remote Desktop/Livestream. Approved first activation instead publishes a root-owned exact-release handoff under `/run/clientflow`; the already visible GUI validates that handoff plus the canonical active symlink/runtime socket, switches to active paths in-place, and the Display runtime adopts its existing PID. The GTK window is therefore not closed/restarted during approval, while rollback removes the handoff and returns the same process to fail-closed pending mode. The superadmin approval payload may carry the client’s kiosk URL; when supplied, backend stores it as canonical Display desired-state in the same approval transaction so the first active Display-agent reconciliation can queue `apply_configuration` without a separate post-approval client edit. After a superadmin approves that exact client, the waiter requires the canonical local `clientflow-kiosk` seat0 Wayland session and repeatedly invokes only the immutable staged `runtime/bin/python -P -m clientflow_release activate` command with the original release-id and approval-reference. The staged canonical activation CLI re-proves backend client approval before runtime mutation. **The operator does not open Aktiver ClientFlow a second time after approval.** Stable updater remains reserved for normal post-activation polling and the explicit pre-first-activation repair path.

The detailed shell blocks in sections 5-7 remain an engineering/release-verification description of the same trust boundary; they are **not** the normal customer/operator handoff. Historical enrollment rows without a durable 55A release binding must fail closed and be revoked/recreated; they must never be rebound to the current catalog.

## 5. Materialize a pinned fresh-install bootstrap before executing installer code

The approved bundle SHA-256 is the external trust anchor. The fresh installer is **not** a second loose trust artifact: schema 8 embeds its exact bytes inside the approved bundle.

The physical handoff must therefore keep one concrete bundle file identity open while it hashes that file, reads `manifest.json`, and extracts the embedded installer. The extracted installer and an exact copy of the approved bundle are materialized into a new root-owned private directory under `/run`; installer code is first executed from that private copy, never from a user-writable build/download pathname.

Run the following as one uninterrupted Bash block in the **same shell** that successfully ran `clientflow_fresh_install_download`. The block reuses the already-exported `BUNDLE` and `APPROVED_BUNDLE_SHA256`; do not retype either value. A bootstrap validation failure returns from the helper instead of exiting the interactive shell, so the transient enrollment authorities remain available for an exact retry/diagnosis. No ClientFlow installer code runs inside the bootstrap block; it uses only host `bash`, `sha256sum`, `tar`, `python3`, `stat`, `cmp`, and filesystem primitives:

```bash
clientflow_materialize_fresh_bootstrap() {
  # These values were already pinned by clientflow_fresh_install_download in
  # this same shell. Do not retype or replace either trust value here.
  test -n "${BUNDLE:-}" || { echo "BUNDLE mangler fra fresh-install handoff" >&2; return 1; }
  test -n "${APPROVED_BUNDLE_SHA256:-}" || {
    echo "APPROVED_BUNDLE_SHA256 mangler fra fresh-install handoff" >&2
    return 1
  }

  BOOTSTRAP_DIR="$(
    sudo /usr/bin/mktemp -d /run/clientflow-fresh-install.XXXXXXXX
  )" || return 1
  sudo /usr/bin/chown root:root "$BOOTSTRAP_DIR" || return 1
  sudo /usr/bin/chmod 0700 "$BOOTSTRAP_DIR" || return 1

  BOOTSTRAP_RESULT=()
  mapfile -t BOOTSTRAP_RESULT < <(
    sudo /usr/bin/bash -s -- \
      "$BUNDLE" \
      "$APPROVED_BUNDLE_SHA256" \
      "$BOOTSTRAP_DIR" <<'CLIENTFLOW_BOOTSTRAP'
set -euo pipefail

BUNDLE_PATH=$1
EXPECTED_BUNDLE_SHA256=$2
BOOTSTRAP_DIR=$3

# One root process opens the untrusted pathname exactly once. Whatever bytes
# were opened must match the externally approved whole-bundle SHA-256.
exec {BUNDLE_FD}<"$BUNDLE_PATH"
BUNDLE_FD_PATH="/proc/$$/fd/$BUNDLE_FD"

test "$(/usr/bin/stat -Lc %F "$BUNDLE_FD_PATH")" = "regular file"
printf '%s  %s\n' \
  "$EXPECTED_BUNDLE_SHA256" \
  "$BUNDLE_FD_PATH" |
  /usr/bin/sha256sum --check --strict - >&2

read -r RELEASE_ID INSTALLER_FILE INSTALLER_SIZE INSTALLER_SHA256 < <(
  /usr/bin/tar -xOf "$BUNDLE_FD_PATH" manifest.json |
  /usr/bin/python3 -I -c \
    'import json,sys; m=json.load(sys.stdin); x=m["fresh_installer"]; print(m["release_id"], x["file"], x["size"], x["sha256"])'
)

test -n "$RELEASE_ID"
case "$INSTALLER_FILE" in
  clientflow-installer-*.pyz) ;;
  *) echo "Ugyldigt fresh_installer-filnavn" >&2; exit 1 ;;
esac
case "$INSTALLER_SIZE" in
  ''|*[!0-9]*) echo "Ugyldig fresh_installer-størrelse" >&2; exit 1 ;;
esac
case "$INSTALLER_SHA256" in
  [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]*)
    test "${#INSTALLER_SHA256}" -eq 64
    ;;
  *) echo "Ugyldig fresh_installer-SHA-256" >&2; exit 1 ;;
esac

PRIVATE_BUNDLE="$BOOTSTRAP_DIR/clientflow-approved.tar"
PRIVATE_INSTALLER="$BOOTSTRAP_DIR/$INSTALLER_FILE"
TMP_BUNDLE="$BOOTSTRAP_DIR/.bundle.tmp"
TMP_INSTALLER="$BOOTSTRAP_DIR/.installer.tmp"

# Copy from the same pinned bundle identity that passed the external hash gate.
# Extract the installer from that same open bundle, never from a second path.
cat "$BUNDLE_FD_PATH" >"$TMP_BUNDLE"
/usr/bin/tar -xOf "$BUNDLE_FD_PATH" "$INSTALLER_FILE" >"$TMP_INSTALLER"

/usr/bin/chown root:root "$TMP_BUNDLE" "$TMP_INSTALLER"
/usr/bin/chmod 0400 "$TMP_BUNDLE"
/usr/bin/chmod 0500 "$TMP_INSTALLER"

test "$(/usr/bin/stat -Lc %s "$TMP_INSTALLER")" -eq "$INSTALLER_SIZE"
printf '%s  %s\n' "$INSTALLER_SHA256" "$TMP_INSTALLER" |
  /usr/bin/sha256sum --check --strict - >&2
printf '%s  %s\n' "$EXPECTED_BUNDLE_SHA256" "$TMP_BUNDLE" |
  /usr/bin/sha256sum --check --strict - >&2

/usr/bin/mv -n "$TMP_BUNDLE" "$PRIVATE_BUNDLE"
/usr/bin/mv -n "$TMP_INSTALLER" "$PRIVATE_INSTALLER"
test -f "$PRIVATE_BUNDLE"
test -f "$PRIVATE_INSTALLER"

# Prove the private bundle copy still equals the pinned opened bytes.
cmp -s "$BUNDLE_FD_PATH" "$PRIVATE_BUNDLE"

# Stdout is deliberately reserved for these three machine-readable values;
# integrity-check output above is sent to stderr and remains visible.
printf '%s\n' "$RELEASE_ID"
printf '%s\n' "$PRIVATE_BUNDLE"
printf '%s\n' "$PRIVATE_INSTALLER"
CLIENTFLOW_BOOTSTRAP
  )

  test "${#BOOTSTRAP_RESULT[@]}" -eq 3 || return 1
  BOOTSTRAP_RELEASE_ID="${BOOTSTRAP_RESULT[0]}"
  BOOTSTRAP_BUNDLE="${BOOTSTRAP_RESULT[1]}"
  BOOTSTRAP_INSTALLER="${BOOTSTRAP_RESULT[2]}"

  test "$BOOTSTRAP_BUNDLE" = "$BOOTSTRAP_DIR/clientflow-approved.tar" || return 1
  case "$BOOTSTRAP_INSTALLER" in
    "$BOOTSTRAP_DIR"/clientflow-installer-*.pyz) ;;
    *) echo "Ugyldig materialiseret installersti" >&2; return 1 ;;
  esac
}

if clientflow_materialize_fresh_bootstrap; then
  unset -f clientflow_materialize_fresh_bootstrap
  printf '%s\n' 'Fresh-install bootstrap materialized from the pinned handoff.'
else
  BOOTSTRAP_RC=$?
  unset -f clientflow_materialize_fresh_bootstrap
  printf '%s\n' 'STOP: fresh-install bootstrap failed; keep this shell open and clean the private bootstrap directory.' >&2
fi
```

If any check fails, remove the private bootstrap directory and do not run installer code:

```bash
sudo /usr/bin/rm -rf -- "$BOOTSTRAP_DIR"
```

The two root-owned files in `$BOOTSTRAP_DIR` are now the only accepted fresh-install inputs. The original download/build paths are no longer referenced. `BOOTSTRAP_RELEASE_ID` and `BOOTSTRAP_INSTALLER` came from the same pinned approved bundle manifest used for extraction; no release version or installer filename is hardcoded by the procedure.

Verify the private handoff once more through the installer parser:

```bash
sudo /usr/bin/python3 -I "$BOOTSTRAP_INSTALLER" verify \
  --bundle "$BOOTSTRAP_BUNDLE" \
  --expected-bundle-sha256 "$APPROVED_BUNDLE_SHA256"
```

## 6. Fresh installation

Installation is for a clean Ubuntu Desktop 26.04 `amd64` client. The Ubuntu bootstrap user is only the temporary operator session; after committed claim the installer creates the fixed dedicated kiosk account `clientflow-kiosk` plus the fixed local administrator `cfadmin`. The **first** consuming claim requires the same one-time enrollment code and signed `FRESH_INSTALL_AUTHORIZATION` that authorized the exact approved bundle download. Both are transient capabilities and must not be written into ClientFlow install-state.

The generated admin handoff is non-secret: paste it first, then run `clientflow_fresh_install_download` and paste the separately copied enrollment code and signed authorization only at its hidden prompts. The function keeps `ENROLLMENT_CODE` and `FRESH_INSTALL_AUTHORIZATION` as transient values in the same shell for the later consuming claim, while neither capability appears in the pasted handoff command or shell history. Keep that same shell and require both before starting the first mutation:

```bash
test -n "${ENROLLMENT_CODE:-}"
test -n "${FRESH_INSTALL_AUTHORIZATION:-}"
test -n "${CLIENTFLOW_CLIENT_NAME:-}"

INSTALL_ARGS=(
  install
  --bundle "$BOOTSTRAP_BUNDLE"
  --expected-bundle-sha256 "$APPROVED_BUNDLE_SHA256"
  --backend-url https://<backend-origin>
  --fresh-install-authority-stdin
  --kiosk-user clientflow-kiosk
  --name "$CLIENTFLOW_CLIENT_NAME"
)
if test -n "${CLIENTFLOW_LOCALITY:-}"; then
  INSTALL_ARGS+=(--locality "$CLIENTFLOW_LOCALITY")
fi
if test -n "${CLIENTFLOW_BOOTSTRAP_NETWORK_UUID:-}"; then
  INSTALL_ARGS+=(--bootstrap-network-connection-uuid "$CLIENTFLOW_BOOTSTRAP_NETWORK_UUID")
fi

printf '%s\n%s\n' "$ENROLLMENT_CODE" "$FRESH_INSTALL_AUTHORIZATION" |
  sudo /usr/bin/python3 -I "$BOOTSTRAP_INSTALLER" "${INSTALL_ARGS[@]}"

unset ENROLLMENT_CODE FRESH_INSTALL_AUTHORIZATION
```



Before the block above, set `CLIENTFLOW_CLIENT_NAME` explicitly to the physical client's intended backend name. `CLIENTFLOW_LOCALITY` is optional. The installer no longer allows a brand-new consuming claim to silently fall back to hostname/"Ny Display-klient"; the explicit name and locality are persisted as non-secret lifecycle metadata and must remain identical on crash/resume.

Fresh install also performs a read-only NetworkManager/backend preflight **before** it reads the enrollment code or signed authorization from stdin. Ubuntu Desktop must have a running NetworkManager with at least one connected non-loopback device, and the configured backend `/health` endpoint must return canonical `{"status":"ok"}` over the same TLS trust path.

If the current connection is a temporary factory/test WiFi or Ethernet profile that ClientFlow should remove after healthy first activation, obtain its active NetworkManager UUID and set `CLIENTFLOW_BOOTSTRAP_NETWORK_UUID` before running the block. This is an explicit ownership marker. ClientFlow never enumerates-and-deletes arbitrary saved profiles: only the exact active UUID/type/name recorded before claim may later be deleted. Leave the variable unset for permanent customer/site connectivity.

The one-time enrollment code and signed fresh-install authorization are passed only over stdin; they are never present in the privileged installer argv recorded by `sudo`/journald. The variables are unset immediately after a successful claim/install return.


After the backend claim has committed, the installer restores the physically proven legacy human-account contract before materializing the runtime definitions: `clientflow-kiosk` is created as the dedicated non-admin autologin account, while `cfadmin` is created as the local sudo administrator. The installer prompts twice for the `cfadmin` password through the controlling TTY; the cleartext password is never included in argv or persisted in ClientFlow state. This account mutation remains post-claim so a definitive claim mismatch cannot leave local human-account state behind.

The installer derives a non-secret release binding from the locally verified approved bundle: release ID/version/sequence, whole-bundle SHA-256/size, immutable approval reference, candidate provenance and source commit. Backend claim verifies that complete binding against the signed authorization for the same enrollment-token **before** creating client/credential state or consuming the code. The existing enrollment receipt then commits its resume-proof hash to that exact binding, so crash recovery cannot switch release provenance without introducing a parallel release-authority table.

Before the first claim request, the installer may persist only the minimum crash-resume material required to survive an ambiguous consuming transaction: install ID/seed, optional pinned CA, and the system/update private keys whose public material is committed by the receipt. Release staging, managed systemd definitions, sysusers and tmpfiles are deferred until the claim succeeds. A definitive HTTP 4xx rejection of the first claim removes that pre-claim material and restores the original clean ClientFlow filesystem state; transport failures, invalid/ambiguous responses and HTTP 5xx retain the minimum material because the backend may already have committed the receipt.

If the install command is interrupted after local install-state exists, rerun against the **same** bundle, backend and kiosk user. If the original one-time code/authorization are no longer available, those two options may be omitted only for recovery: the backend will resume without them **only if** the first claim had already committed a receipt whose resume-proof commitment matches the same install ID and exact release binding, while the original system/update keys still match. If consumption never committed, the retry is rejected instead of silently authorizing a different release.

That `install` recovery applies only while the local release transaction is still pre-activation. Once an activation intent exists or an active release/symlink is present, rerunning fresh `install` is rejected **before** updater/systemd mutation; continue with the canonical activation/update recovery instead. This prevents a stale `pending_manual_activation` install-state from disabling or otherwise mutating the update plane of an already activated client.

The fresh installer provisions the canonical domain/update credentials, immutable release files and rendered systemd definitions. It also materializes the stable updater host, but `clientflow-updater.timer` is explicitly kept `disabled` and `inactive`. It stops at durable `pending_manual_activation`. In normal customer UX the outer **02 Aktiver ClientFlow** helper then runs the staged runtime's narrow `clientflow_runtime.display_session_prepare` module, which materializes only the minimum GDM/AccountsService login baseline, enables the first-activation approval waiter and offers one operator-confirmed reboot using `systemctl --no-block --check-inhibitors=no reboot` with a 10-second command timeout and no `--force`. Once that reboot is queued, **02** returns and performs no active-release-only work in the same boot: kiosk lockdown and final handoff are forbidden until canonical first activation has durably produced an active release. This pre-activation preparation does not install/start Chrome, start ClientFlow runtime services, switch `/opt/clientflow/active`, enable `clientflow.target`, or weaken activation health. It does install the bootstrap-owned status-only local GUI service described above; that service validates the exact staged release, waits for the canonical kiosk Wayland socket, drops root to `clientflow-kiosk`, and execs the staged `client-runtime/libexec/local-gui` with `CLIENTFLOW_GUI_MODE=preactivation`. At this point the newly claimed client is still backend-pending, so its update credential is expected to remain backend-rejected and the client must not poll the update plane. A superadmin must approve that exact client through the existing canonical backend approval flow before local activation can succeed.

## 7. Backend approval and canonical first activation

Backend approval is explicit and manual; the subsequent local first-activation dispatch is automatic in the normal legacy-compatible customer flow. Before any local runtime mutation, first activation proves that the already-provisioned `status` credential is active by requesting its canonical backend token. Pending, rejected, malformed or unavailable approval proof fails closed before `/opt/clientflow/active`, managed systemd definitions or runtime services are changed. The stable updater timer also remains disabled during this proof. This is a client-lifecycle approval gate, not a new release authority.

After the exact client has been approved in the backend, `clientflow-first-activation.service` invokes the same canonical staged command automatically; no second operator click is required. For engineering verification, the equivalent canonical staged invocation is:

```bash
RELEASE_ROOT="/opt/clientflow/releases/$BOOTSTRAP_RELEASE_ID"
sudo env \
  PYTHONDONTWRITEBYTECODE=1 \
  PYTHONNOUSERSITE=1 \
  PYTHONPATH="$RELEASE_ROOT/release/lib" \
  "$RELEASE_ROOT/runtime/bin/python" -P -m clientflow_release activate \
  --release-id "$BOOTSTRAP_RELEASE_ID" \
  --expected-release-approval-reference <RELEASE_APPROVAL_REFERENCE>
```

The pre-activation reboot has already made the canonical GDM/autologin login configuration authoritative and established the kiosk Wayland session required by Display readiness. Full Display platform preparation reasserts the complete kiosk host baseline during activation but does not restart `gdm3` inside the transaction. The baseline keeps Chrome in normal browser mode with `--start-fullscreen` (never `--kiosk`), disables idle lock/screensaver/suspend/dim, blocks Bluetooth, suppresses kiosk-user update/crash popups, hides and ACL-blocks local Settings/Terminal/package/network/Bluetooth administration apps for the kiosk user, installs a kiosk-user-only polkit deny rule for privileged system changes, preserves logout/user-switch for `cfadmin`, and enforces Europe/Copenhagen + NTP.

The local GTK4 GUI preserves the proven legacy technician workflow as a V2-native surface: `Handlinger`, `Systeminfo`, `Kioskinfo`, `Netværksinfo` and `Kalender – næste 7 dage`, including separate active/WiFi/LAN IP+MAC copy fields. Fresh install publishes only non-secret name/locality/client metadata in `/var/lib/clientflow/client-public.json`; enrollment credentials and keys remain private. Local support is bounded to `clientflow-recovery status|bundle|restart`, where restart addresses only `clientflow.target`. `clientflow-switch-user-admin` only locks the exact active `clientflow-kiosk` seat0 session so GDM can present `cfadmin`; it has no privileged shell or frozen-domain mutation path.

After activation health is green, the installer removes the temporary Ubuntu bootstrap user and, if and only if an exact NetworkManager profile was explicitly marked during preclaim, deletes that exact profile. The install-state is first durably marked `activated`; if profile cleanup fails or the UUID/type/name no longer matches, cleanup fails closed and the exact marker remains pending for a same-release activation retry. Unmarked customer/site profiles are never touched.

After activation health is green, the boot-enabled first-activation waiter applies and verifies kiosk lockdown through the active immutable release, durably stages `customer-handoff.json` with the current boot-id, and queues one controlled final reboot before the reboot/reconnect verification gate. The waiter remains recoverable until a different boot-id is observed; only then is the temporary bootstrap/waiter retired. This prevents a same-boot fall-through from `pending_manual_activation` into active-release-only lockdown and preserves crash recovery if final reboot dispatch fails. The reboot is part of kiosk-session materialization, not release authority.

Release staging is serialized against activation recovery: while `activation_intent` is present, `stage_bundle()` rejects any new release before extraction or filesystem staging begins. This prevents the updater/controller from layering a second release transaction over a crash-resume of first activation or an in-place activation. Once the existing activation is durably completed or rolled back and the intent is cleared, the verified deployment can be retried normally.

Staging has already persisted the approved bundle SHA-256/size, candidate SHA-256, source commit and immutable release-approval reference. Activation first requires the operator-provided expected release-approval reference to match that staged provenance; it is not a new free-form approval. Fresh first-activation authorization is keyed from durable `active_release_id`, not from the active-symlink: if a crash leaves the target symlink in place while first activation is still uncommitted, every activation resume must re-prove the same client is backend-approved before further local mutation. It then switches `/opt/clientflow/active`, applies managed definitions and starts `clientflow.target` **without boot-enabling it** so runtime health can be evaluated fail-closed. A successful health boundary is persisted while the exact `activation_intent` is still durable; only after that durable proof may `clientflow.target` be enabled for reboot persistence. This ordering applies to first activation and in-place update activation/rollback, so abrupt power loss before health cannot make an unverified release auto-start on the next boot. Only after first-activation health is durably green is `clientflow-updater.timer` enabled and started. If first activation fails at any point, rollback returns to staged/pending with no active release, `clientflow.target` disabled and the updater timer disabled/inactive.

### Pre-first-activation repair

A failed first activation must not require wipe, re-enrollment, a new client identity or cloned state. When the client is already backend-approved but still has **no active release**, a superadmin may explicitly authorize a `pre_first_activation_repair` deployment to one exact, strictly newer approved catalog release. Backend derives the current baseline from the server-side `client_enrolled` claim audit written in the same claim transaction and rejects repair if a canonical Status runtime is online, the claim binding is unavailable/invalid, the target is not newer, or no repair reason is supplied. Normal deployments still require a fresh online canonical Status version.

The pending client keeps `clientflow-updater.timer` disabled. After the repair deployment has been authorized, run the persistent stable updater host explicitly:

```bash
sudo /usr/bin/python3 -I /usr/lib/clientflow/updater/clientflow-updater.pyz repair-first-activation
```

This operator command is intentionally stored in the stable updater plane rather than the transient `$BOOTSTRAP_INSTALLER` under `/run`, so a reboot after the failed activation cannot remove the repair capability. The command first proves the local state is still the exact original `pending_manual_activation` claim baseline with `active_release_id=None`, no active symlink and no activation intent. It then uses the existing update identity to fetch the backend-authorized exact whole bundle, verifies it through the normal updater boundary, stages it through the normal release transaction, obtains backend activation authorization, re-proves the existing backend client-approval gate, and health-activates the repair target.

Successful repaired first activation preserves the immutable original `fresh_install_binding` as historical claim authority, records the newer first active release separately, cleans up the recorded bootstrap user, and only then opens the normal updater timer. Any mismatch fails closed without wipe or re-enrollment.

## 8. Validation before deployment

At minimum:

```bash
python -m compileall -q backend/service1 backend/migrations client/runtime client/release/lib scripts
python -m pytest -q \
  backend/tests/test_clientflow_operational_compatibility_gate.py \
  backend/tests/test_clientflow_activation_intent.py \
  backend/tests/test_*source*.py \
  scripts/tests/test_clientflow_release_procedure_contract.py
```

A release/install change is not accepted as physically validated until the relevant Ubuntu installation/update and frozen-domain regressions have been run.


## 1.4.0 / 1250 baseline transition (staged, not approved by this document)

The new source identity is separate from the active release catalog. Until the
1250 bytes are reproducibly built, approved, published and physically tested,
the old approved catalog and its recovery dependencies remain intact.

The retirement review is deliberately split into independent inventories:

- `scripts/audit_clientflow_140_retirement.py`: read-only central Render
  PostgreSQL and artifact-store dependency review after baseline acceptance.
- `clientflow-release-transaction release-inventory`: explicit local root
  inspection, using the existing transaction lock. It distinguishes protected
  release directories from review-only entries and flags journal mismatches.
  It does not verify every payload byte, report a deployment outcome, mutate
  the journal, remove a directory or authorize deletion.

A successful snapshot is not permission to prune. Preserve the active,
previous and staged releases, unresolved controller transactions and recovery
evidence until the relevant installation and reboot have been accepted.
Never lower the persisted highest release sequence during cleanup.
Manual signed downgrade remains disabled for this first 1.4 baseline.

Historical source-freeze reports, changed-file lists, approval evidence and
test fixtures are historical records, not current installation instructions.
Consolidate operational instructions here and retain version-specific evidence
until source/test references and release provenance have been checked. Do not
remove files merely because their names contain an older version.

### 1250 pre-cutover physical pilot

The 1250 pilot is separate from the ordinary post-acceptance standard orders.
The source-stage `EXPECTED_APPROVAL_SHA256 = None` in
`backend/service1/clientflow_pilot_1250.py` deliberately blocks both pilot
availability and authorization. After reproducible main build, approval and
immutable archive, a reviewed follow-up commit must pin the exact actual
approval JSON and the Render store must contain those exact signed bytes.
No guessed hash or synthetic fixture may be used for this purpose.

The pilot may then be reviewed through
`GET /api/clientflow/standard-deployments/pilot/availability`, and explicitly
ordered through `POST /api/clientflow/standard-deployments/pilot/authorize`.
It is limited to Viborg1 (client ID 3), fresh canonical 1.3.47 and Ubuntu
26.04, with all legacy, fleet and fresh-install holds closed. The operator
must first physically prepare Viborg1 using the verified
`scripts/clientflow_63d83b_prepare_viborg1.py` procedure and attest that
preparation; this is not a substitute for the local activation guards.
The order is one-shot and uses the existing signed artifact and updater
transaction. It does not promote the catalog or record physical acceptance.

### Post-activation boot boundary

For forward updates handled by the 1.4 controller, successful activation is
not terminal. The deployment stays in health_check until a durable, exact
deployment-bound reboot request has crossed a kernel boot-ID boundary and
the immutable release tree and required services/sockets are verified.
The request is at most once; a lost or failed request requires operator
review, not an automatic reboot loop. The shared installation lock stays
owned until the proven outcome. Chrome is inhibited during the active
release maintenance phases. The first 1248-to-1250 update is executed by
1248 code and therefore needs a separately witnessed physical reboot;
its earlier backend succeeded event is not evidence of post-boot health.

For the first baseline transition the new active transaction helper offers
`baseline-boot-evidence --expected-release-id clientflow-1.4.0-seq-1250 --expected-bundle-sha256` before the operator's reboot,
then the same command with `--previous-boot-id` from that first observation.
It checks the exact active 1250 provenance, absence of temporary media overrides
and existing release health contract under a shared transaction lock. The report
is supporting evidence only; it does not assert physical UI/media acceptance,
automatic reboot, backend approval or deletion authorization.


### Separation of daily release operations and release qualification (69F-I38M)

The ordinary Administration → ClientFlow Releases workspace exposes update and selected rollback, read-only client and operation status, and history. Release engineering is a separate workflow, not another step for daily administrators. The protected `/administration/releasekvalifikation` route is for exceptional release qualification, retention and recovery work; it is deliberately not a daily navigation item. The same superadministrator route protection and backend authorization checks remain in force; this presentation separation is not a new role or security boundary.

Physical acceptance is an explicit human attestation of the exact approved artifact and authenticated recovery evidence; never infer it from CI, installation success or telemetry. Complete release qualification before exposing a general release for ordinary orders. Keep the existing source-reviewed catalog and database promotion gates. The current transitional release must still receive its recorded acceptance before promotion. No pilot release or new authority is created by the engineering workspace.


### Coordinated Render delivery (69F-I38N)

The active Display frontend and backend are independent Render services with manual deploys. After green main CI, review changed paths and dependency compatibility, deploy every affected service from the intended main commit, and verify each relevant deploy is `live` with its exact commit before requesting browser acceptance. A backend deployment alone does not publish React changes. Record the service/commit pair and use the actual browser UI for acceptance. Do not restart an unaffected service merely to synchronize commit labels; coordinate both when the API/UI contract changes. Do not build or reinstall a ClientFlow bundle for server-only presentation changes.


### Automated general-release qualification (69F-I39A)

There is one general-release lifecycle. A dedicated physical test client is a test instrument, not a pilot distribution channel. Do not introduce pilot releases or private staging. The routine release process must ultimately consume authenticated automated test observations, not a superadministrator form.

The read-only promotion review now supports `--machine-qualification` under the same secure artifact lock and repeatable-read local PostgreSQL transaction. It runs the current registered-release, source-control, security, quiescence, interlock, exact store, archive reference, durable installation and authenticated recovery verifiers. It records exact artifact identity, runtime commit, fixed mandatory coverage and an observation digest. Missing functional evidence is `NOT_OBSERVED`, never PASS. The pinned archive reference is historical evidence, not fresh network verification. An incoming recovery is not a selected rollback or reinstall test.

This observation is not a signature or promotion grant and does not create human acceptance. The independent automated functional producers and the separate machine-admission/promotion transaction must be implemented and qualified before replacing the historical human acceptance gate. Never copy or synthesize human attestation fields. The current transitional acceptance remains blocked until authentic applicable evidence is recorded. No catalog, registry, release sequence, release artifact or deployment authority changes as part of this package.

The source-CI observer reads only the canonical GitHub API for the artifact's immutable source commit, not the current Render or main commit. It verifies the newest canonical push run, its exact attempt and required job coverage before taking the database lock. API unavailability blocks qualification. The re-entry observer reads selected rollback closures linked to a completed exact high-water reinstall, verifies original and subsequent authenticated success, closure digest, credential-bound issuance, chronology and archive identity. Server and Local evidence are evaluated separately. No ordinary installation or automatic failed-update recovery is counted as a selected rollback exercise.


### Authenticated live runtime qualification (69F-I39B)

The machine qualification observation additionally requires seven distinct live runtime checks from the existing Status, Display and System credentials: current matching boot and exact target version on all domains, kiosk running and recent measured fullscreen, kiosk lockdown enforcement, continuously required service status, network and synchronized time, desired/reported configuration revision, and known fresh APT/fwupd inventory. Durable report times must be fresh within the existing presence lease and after the latest completed deployment; an ephemeral heartbeat cannot make old payload evidence fresh. Freshness limits are conservative qualification limits, not new polling or installation policy. Only allowlisted observations are returned; no kiosk URL, network addresses, raw status payloads or credentials. Unsupported or stale inventory blocks the corresponding check. Running/fullscreen telemetry is not a content or physical pixel test, and configuration telemetry is not a rendered browser test. The separate end-to-end functional requirements remain mandatory and NOT_OBSERVED until independently implemented and authenticated. No new release, pilot, deployment authority or mutable client files are introduced.


### Executable rendered browser qualification (69F-I39C)

Canonical frontend CI additionally launches an actual disposable Chromium browser against the real release administration React modules on a loopback-only Vite fixture server. The isolated test has no live account, client, backend credentials or release authority. It verifies the two ordinary action panels, responsive layout and borders, read-only target, organization/search/selection reset, review dialog/password gate, chronological history, realtime policy closure, fail-closed invalid snapshot and selected rollback Server-first/Local-only/unverified source rendering. Only the explicit synthetic inventory and realtime operations are permitted; any other API call fails the job. The browser test is required in frontend CI, not an optional diagnostic. Its PASS proves browser behavior against the synthetic fixtures only. Do not equate it with the live authenticated browser/physical client functional checks or fill those mandatory qualification fields from CI alone. No pilot releases, staging releases, new customer-facing routes or client changes are introduced.

The browser fixture is compiled into a disposable output directory and served by the isolated loopback preview server, independently of the production dist. It does not depend on Vite development dependency optimization. Navigation, fixture loading, script exceptions and bounded per-check progress diagnostics fail explicitly rather than hiding browser startup errors behind an undifferentiated timeout.

### Display configuration protocol qualification (69F-I39F)

Desired Display configuration is stored in schema 1; the agent configuration command uses schema 2 for agents supporting the existing v2 protocol (from 1.3.12). Qualification uses the authenticated agent version and existing protocol capability rule to require the exact expected wire schema, durable revision and refresh interval. This does not certify screen content. A windowed kiosk and disabled lockdown still block qualification. An inaccessible canonical GitHub CI API must remain NOT_OBSERVED; authenticated access needs repository-scoped read-only Actions permission, never a manually inserted PASS or a write token.

### Kiosk quick-settings guard runtime sandbox (69F-I39I)

Physical 1255 diagnostics on Viborg1 established that the normal kiosk GNOME values were correct, but the quick guard's strict mount namespace returned dconf diagnostics for its read-only kiosk runtime directory. The successor source permits writes only to the materialized canonical kiosk UID runtime directory, retaining strict system and read-only home protection and the existing irreversible child privilege drop. The directory may be absent before login; an actual failure restarts with a bounded delay, not on normal lockdown disable. GSettings stderr is kept separate and any diagnostic blocks successful enforcement even with exit zero. The change requires a new signed general release and actual host validation; source CI does not certify physical lockdown or modify the immutable 1255 payload. Do not patch an active release in place or weaken the qualification gate.

### Livestream startup budget (69F-I39M)

Physical 1255 observations on Viborg1 (2026-12-03) recorded healthy first HLS segments in 2.02 seconds and a bounded-mode first segment in 19.04 seconds. Earlier bounded attempts were stopped at the former 14-second budget; a persistent PipeWire zero-buffer condition also exceeded 25 seconds. Preserve the normal 12-second fast path and use the same bounded 25-second window for both initial fallback and subsequent retries. Allow 60 seconds for the start-only producer observation under the existing renewable command lease; retain the 45-second stop observation, generation checks, bounded backoff and native geometry. This is a startup-budget correction, not proof of eliminating the underlying zero-frame condition. No screen, PipeWire, or GNOME restart is authorized by qualification; actual frame progression and concurrent native RDP remain mandatory physical evidence.

### Livestream local readiness evidence (69F-I39N)

The producer must observe an HLS playlist with at least one allowlisted, referenced nonempty regular MPEG-TS segment before reporting local running state. Reject symlinks, special files, path traversal, external references and incomplete playlists; do not infer decoded frames or server publication from local readiness. Preserve the existing capture timeout, stop and backoff contracts. This hardens acknowledgement evidence and does not resolve the upstream intermittent Mutter/PipeWire zero-buffer condition.

### Livestream compositor incident and intent-safe recovery (69F-I39Q)

Physical 1255 observation on Viborg1: a fullscreen start produced zero buffers despite active Mutter/PipeWire nodes and link; leaving fullscreen restored Livestream, and returning to fullscreen retained video. Upstream Mutter !5276 / issue #3903 and Ubuntu LP #2175542 describe SHM capture starvation during direct scanout. This is a credible hypothesis, not proof of the installed package version, negotiated buffer allocator, or exact cause. Do not equate negotiated caps with actual memory allocation. Startup logs now report bounded memory caps labels, without frame data. A producer checks broker intent during readiness polling, before launching each attempt and before acknowledging local readiness; superseded startup is cancelled without fallback or failure-backoff. No automated F11, compositor restart, global scanout disable, unsafe Shell Eval, unofficial package installation or change to the signed active release. Official Ubuntu fixes must be qualified on the physical host. Source CI does not certify physical recovery, decoded frames, or concurrent native RDP.

### Narrow DMA-BUF recovery candidate (69F-I39U)

Physical 1255 probe on Viborg1: installed libmutter-18-0 50.1-0ubuntu2.5, i915 GPU, Wayland EGL context and existing GL plugins. Both normal and DMA-BUF test paths delivered 20 source and 20 encoded buffers at native 2560x1080; the latter verified 20 DMA-BUF-backed source buffers. The probe did not reproduce the fault and counted zero mux buffers (single-buffer-only probe), so actual HLS publication, browser decode and concurrent RDP remain unverified. For this exact installed Mutter package only, use the physically observed GL-import chain after normal readiness timeout, with bounded legacy and DMA-BUF alternation on subsequent retries. Other/unknown package versions retain legacy policy. GL environment is scoped to the capture child; no package, group, sandbox, desktop, geometry, codec or transport changes. Missing GL support fails the attempt and retains normal bounded recovery. Full physical acceptance of the signed successor and actual fallback under a reproduced fault are mandatory; no source-only claim of resolving the upstream incident.

### Six-domain machine qualification prerequisites (69F-I39V)

Terminal and Remote Desktop agents now send a durable process-status checkpoint at 60-second intervals in addition to existing relay connection status (Terminal). A transient status failure is bounded by the checkpoint interval and does not terminate a relay or log raw transport bodies. The existing same-boot machine gate now includes the three isolated domains in addition to Status, Display and System, checking exact target agent version, current boot, fresh post-install server timestamp and active credential. Terminal/Remote Desktop require exact stored credential ID; Livestream's existing authenticated status route does not persist credential ID, so the evidence explicitly records that limitation and requires one active domain credential predating the report. All 32 check names and authority flags are unchanged. A reachable agent, socket, session or published media is not proof of terminal/file round trips, decoded frames, RDP input/login, or rendered UI. These functional requirements remain NOT_OBSERVED until independently authenticated actual observations exist. Older installed clients may fail the new freshness prerequisite; no compatibility bypass or automatic promotion is authorized.

### Credential-bound Livestream publication evidence (69F-I39W)

Historical 63D-54 verification continues to use the exact pinned source commit and SHA-256; the evolved Remote Desktop agent is no longer compared to historical runtime bytes. The authenticated Livestream status writer now strips any client-provided reserved binding and records a server-derived digest of the actual credential identity and token version. No schema migration or wire change; old unbound reports are NOT accepted for the six-domain identity gate until the next authenticated status. Qualification also observes fresh accepted manifest timestamps and matching producer/uploader generation and sequence ranges. This is supporting publication evidence only: decoded browser frames, proportions and simultaneous RDP remain NOT_OBSERVED. No release-authority changes.

### Explicit release action blockers (69F-I39X)

The 1254→1255 registry edge is intentionally closed (revision 5); a reported 1255 installation is not an open order authorization. The deployed 1255 source supports rollback request schema 1, whereas selected Server/Local orders require schema 2. The selected delivery/source gates and reviewed bundle-pair sets remain closed until the exact signed successor and its predecessor paths are qualified. The existing managed status and selected inventory now project bounded advisory blocker codes, distinguishing closed transitions, pending standard binding, no newer release, unverified control, closed source protocol, unreviewed exact pairs and unverified Server bytes. Frontend renders these without adding controls, inferring authorization or falling back to local after corrupt Server evidence. Old responses remain readable. Do not reopen an obsolete forward edge, change a signing flag, or populate a pair from a version string to remove a banner. General release readiness requires a real supported successor, authenticated installation and rollback/reinstall closure, and the remaining functional evidence. No pilot or private staging.

### General 1256 source build preparation (69F-I39Y)

Advance only canonical client source identity to 1.4.6 / 1256. Exact closed 1254 catalog, closed registered 1255 edge (revision 5), retained 1252/1254/1255, immutable approval records, trust, and reviewed controller bytes are pinned from the existing integrity manifest in the independent source and handoff gates. The 1256 candidate is build-only: no new registry row, no automatic approval, no selected rollback pair, no new deployment permission and no promotion of 1255. Historical 1255 cannot be rebuilt from changed source. Require green exact main CI, reproducible candidate build and separate exact-byte approval/archive; then plan verified general successor admission and physical qualification. No pilot or private staging, no substitution of prior artifact bytes.

### Documentation and compatibility checkpoint (69F-I40B)

Before ordinary approval or rollout, reconcile affected current guides against the actual candidate, backend and supported installed source contracts. Historical phase notes are not current operator instructions. Server-first selected rollback and verified local-only selection are independent of central retention. The 1.4.6/1256 source build is not proof of multi-source compatibility: supported-source inventory, exact approved source-to-candidate transition evidence and the remaining physical/functional qualification are still required. CI success, reproducibility or an artifact hash alone must not be used to grant ordinary rollout authority. No pilot/private staging or manual compatibility workaround as the ordinary operator workflow.

### Closed 1255 standard transition (69F-I40I)

The observed 69F-I40H read-only proposal returned physical acceptance `2df191aa-620e-4a06-a3ed-c96d02245ebc`, authenticated incoming-failure recovery `f5f7e53a-2a2f-4239-8838-174ab557a1b8`, verified retained store and database dependencies. The exact proposed selector for 1255 is closed; the registry, artifact bytes, and all installation/rollback authority remain unchanged. After reviewed source deployment, apply only the existing `apply_closed_promotion` with fresh checks, the recorded acceptance ID and expected revision 6. This is not a new physical acceptance or claim that 1255's later Quick Guard/Livestream defects are resolved. Preserve the original 1254 selector bytes for historical build verification; 1256 was built from source `56f9a530db506ad7186373cd81df1ec99e8253e3`, approved in run 47202563199 and archived in run 47202918747. Do not rebuild it from this metadata commit. Registration, rotation and qualification of 1256 remain separate closed gates.

### Closed 1256 successor and rotation archive review (69F-I40N)

The 69F-I40M-A operator output confirms control revision 6, the closed 1255 standard, unchanged artifact store and no installation request. The exact already approved 1256 record pins source, candidate, installer, bundle, approval and archive identities. The read-only successor proposal preserves every historical registration and transition, keeps the standard selector unchanged and proposes only the immediate 1255-to-1256 edge (closed). The independent CI job re-downloads and verifies all four old/new rotation archives (1252, 1254, 1255, 1256). No live registry update, store publication, deletion, client order or selected rollback authority is created. Broader compatibility, current runtime inventory, backup restore, maintenance fencing, reviewed rotation transaction and functional qualification remain independent requirements. Do not rebuild 1256 or mistake this review for a release authorization.

### Chained generalized successor rotation (69F-I40Q)

Keep the original completed generalized 1255 review and its receipt unchanged. A future ordinary successor requires a separate source-pinned next review; an unpinned file is rejected. Before starting a new transaction, verify the prior completion against the original control and registry, and verify its actual active store before any new intent or receipt exists. Once a new intent exists, only its exact reviewed transaction may reconcile the store; the predecessor image is restore-only. Require the existing PostgreSQL cluster before startup, the fresh independently restored backup review for activation, and authenticated current inventory under the existing authority lock. The next review pin remains absent: this implementation cannot activate 1256, modify any live bytes or authorize client orders. Future activation must first deploy the exact restore-capable source with the old registry and then separately select the reviewed closed successor. All required archive copies, including archived qualification 1253, are independently reverified by CI; the three active server packages remain distinct from historical archive copies.

### Automatic inventory, no superadministrator preparation (69F-I40T)

The server maintains fresh authenticated fleet inventory during a closed, promoted standard, independent of browser sessions. It reuses the existing System command protocol and records server-originated observations with no human actor; all existing quiescence, credential, boot, revision, archive, recovery and execution gates remain. No periodic browser fleet polling. Pending batches are not superseded; successful observations refresh before expiry and failed batches are retried with bounded cadence. The diagnostic rotation inventory panel is read-only. Selected rollback retrieves the exact client's eligible versions automatically on selection, preserving Server-first precedence and existing order guards. No manual inventory collection is a release prerequisite. This increment does not yet replace physical acceptance, promotion, rotation activation or all other operator qualification procedures with machine qualification; those must be automated without inventing evidence before retiring their historical controls. Superadministrator must ultimately have only Update and Rollback as operation intents, with status/history as observations, not separate technical approvals.

### Exact 1256 rotation draft and automatic runtime observation (69F-I40U)

The 69F-I40S operator-provided authenticated evidence and successful independent archive audit 157 are recorded as a **disabled** rotation draft and a staged rollback archive reference. They do not replace fresh observations. CI compares the actual five independently downloaded archive rows, including manifest and source-tree digests, to the staged reference; all existing historical entries remain byte-identical. The server independently re-observes the live closed promoted standard, exact store, prior recovery, authenticated inventory, high-water and free space without a browser or terminal order. It logs only a non-authorizing readiness summary once per running commit, with bounded retries while evidence is missing. Startup still requires a separate valid activation backup review, current locks, fresh archive revalidation and the exact successor activation. No physical acceptance is invented and no active catalog, registry, release archive, client installation or shared frontend layout changes in this package. The operational frontend remains the approved equal-width Update/Rollback surface; automate inventory without adding a separate user action. Do not equate this preparation with automatic qualification or an activated rotation.

### Separate backup and release lifecycles (69F-I40V)

Backup/export/restore is an independent administrative capability; routine ClientFlow release operations must never depend on an operator ZIP, offsite confirmation or manual backup approval. Historical source-reviewed rotation and retirement receipts and their original validation remain immutable. The new chained ordinary release-artifact transaction has a distinct source-pinned safety contract: exact predecessor receipt and active bytes, existing database cluster, closed authority, fresh authenticated fleet evidence and archive bytes, exclusive runtime/store/DB locks, reversible journal and exact terminal receipt. Its DB authority context performs no DML or commit. Redundant artifact retirement requires the machine-verifiable completed receipt, fresh archive and locked dependencies, not backup evidence or a human retirement approval. No backup capability or policy is modified. The 1256 draft remains disabled; activation and post-rotation retirement are not yet executed. CI must verify these contracts and all existing historical receipt tests. The rollback inventory hook uses stable callbacks without changing visual structure or suppressing lint.

### 1256 interrupted-rotation restore baseline (69F-I40W)

Deploy the exact source-pinned next rotation review with the existing **1255** registry and catalog unchanged. The source pin enables recovery of an interrupted exact 1256 artifact transaction only: the old registry starts ordinarily if no intent exists, verifies the immutable predecessor completion and exact active store, and the authority worker rejects forward execution from the old binding. An existing exact journal may restore the old active links. A subsequent registry cutover must select the proposed registry to enter forward rotation, and all live locks, fresh inventory, and archive checks still apply. The actual forward rotation is not part of this source change. No new release, backup operation, manual approval or frontend change. Historical CI fixtures remove both newer pins in their disposable worktrees; historical receipts are unchanged. The automatic observer now verifies the restore-only pin and emits a bounded pending reason without exposing subprocess output. This baseline does not provide rollback of a completed forward registry transition to a historical server image; the completion receipt remains authoritative.

### Historical regression isolation and live machine diagnostics (69F-I40Y)

The 1255 historical runtime tests explicitly recreate the earlier image without the later 1256 review pin. The completed 1255 promotion contract is verified against its immutable historical review, while the actual runtime selects the newer exact restore-only pin. Unknown or invalid live pins still fail closed. Automatic runtime observation emits only a bounded stage label (source pin, store open/lock/bytes, database snapshot, promotion history, authenticated inventory, rotation dependencies, or store identity); no raw exception or personal data. Render readiness logs use the existing Uvicorn INFO logger. The source change leaves the active registry, selector, approved archives, backup configuration and frontend untouched.

### Closed 1256 register cutover and automatic post-rotation observation (69F-I41A)

Activate the exact previously pinned 1256 closed registry on the already deployed recovery-capable 1255 server baseline. The live automatic readiness receipt was observed on Render at 2026-12-04T16:11:56.424026454Z, source 8beb54cac32d0eecbe821d219ba3f3085e1c93bf, plan c9bec64661df14cc3ec43efba2e81b475f78e066b8036a1168c7107f7ac06622. This historical observation does not grant execution: startup revalidates the current source survey, archive bytes, prior receipt, authority, filesystem locks and journal. The retained active names are 1254, 1255 and 1256 after actual completion; 1255 remains the standard and 1256 remains closed for ordinary ordering. Retain the exact old rollback archive reference separately and activate its independently audited successor reference without changing any prior row. Preserve all prior receipts and parked bytes until independent automatic retirement is available; no client or DB mutation, no backup precondition, no frontend changes. After startup, authenticated inventory refresh supports the exact closed source as well as a promoted closed target, and the automatic post-rotation observer verifies the actual three active files, current database binding, prior authenticated recovery and fresh successor survey. This is not qualification or promotion of 1256.

### Machine-owned artifact retirement and qualification observation (69F-I41D)

Render observed the exact forward rotation receipt at 2026-12-04T16:36:05Z and the automatic postcheck at 2026-12-04T16:38:25Z on fdd8908dfc94a0f0528ccad9862bdac1ae784496, plan c9bec64661df14cc3ec43efba2e81b475f78e066b8036a1168c7107f7ac06622. The new artifact-only retirement contract is derived from the exact pinned review, not a human backup or survey ID. At normal startup after PostgreSQL starts, it independently fetches the approved archive bytes and acquires the existing exclusive mount/store and database authority fences, selecting the latest authenticated successor survey inside the authority lock. Only the exact redundant staged alias and parked outgoing package from this completed rotation can be retired; active names, GitHub bytes, DB records and historical receipts remain. Stale or unavailable fresh evidence before removal safely defers the attempt on the verified closed store until another normal startup; an interrupted removal retains its durable exact journal, and enabled ordering is prohibited until verified retirement. This does not yet retire unrelated historical operation workspaces. No backup dependency or user approval.

The runtime also runs the existing complete machine qualification observer automatically after postcheck and at bounded five-minute intervals. Exact immutable-source GitHub CI is fetched outside DB locks; the real retained store and all required authenticated live checks are read in a repeatable-read read-only transaction. Logs include only the bounded missing/failed check names. Unavailable functional producers remain NOT_OBSERVED; this does not authorize a client installation, fault injection, promotion or selected rollback. Automatic installation admission and real functional producers are still required; an observation is not a qualification certificate. Frontend and approved client binaries remain unchanged.

**Deployment rollback safety:** this first journal-aware source deploy intentionally has `AUTO_RETIREMENT_EXECUTION_ENABLED = False`. It validates the exact completed store and retirement records and emits `DISPLAY_NEXT_RETIREMENT=JOURNAL_AWARE_BASELINE` without modifying release files. The preceding image rejects a retirement intent even if valid. After this source baseline is observed LIVE, the next engineering deployment may enable execution; this baseline can then reopen the verified closed store even after an interrupted or completed cleanup. The retirement record content does not depend on the execution flag. No superadministrator workflow or manual approval is introduced. Actual removal is not claimed before the executor produces its receipt.


### Activate journaled automatic retirement and independent qualification observation (69F-I42A)

GitHub main CI #2583 passed on 8824def7f4ffd91a55295263fbe2b107a8894aa4; Render deployment dep-dc9f0i7lot8c73c53hgg became LIVE at 2026-12-04T16:56:14Z. The exact startup receipt DISPLAY_NEXT_RETIREMENT=JOURNAL_AWARE_BASELINE was observed at 16:56:03Z. Activate the existing scoped executor for the completed 1256 plan without altering the immutable retirement record, archive references, retained registry, catalog, frontend or approved client binaries. The preceding LIVE journal-aware source can still reopen the exact closed store after an interruption. Fresh archive and authority failures before removal defer without authorizing any order, with bounded diagnostic phase; failures after entering removal remain fail-closed. Completion requires the durable receipt plus verification of the exact active store. This is automatic on normal startup; a stale survey can still defer until a later startup.

At 16:58:31Z the live machine observer recorded 24 blockers for 1256 and promotion_authorized=false. The actual live qualifier must continue after a restart even when the historical post-rotation observation cannot match the new client installation or recovery state. Run both bounded observers independently on the existing cadence; the qualifier's own verified store, identity and read-only transaction remain required. Only allowlisted exception types are logged on failure. No installation, fault injection, physical acceptance, promotion or selected rollback authority is created by this change. The existing qualification-health-guard requires an attended root console; machine recovery needs a separately authenticated client-side mechanism rather than a server flag or a forged arm receipt.


### Real server-owned first installation of the closed 1256 general release (69F-I42B)

The root single-node startup always removes inherited machine-readiness input and exports a process-local proof only after its own durable automatic retirement completion verification. The periodic internal coordinator requires this exact completed rotation, the immutable closed 1256 registry, exact original source CI, all three actually verified retained packages under a shared store lock, and the complete current authenticated sole test client inventory (client 3 on 1255 with high-water 1255). Under the existing NOWAIT authority table locks and client/control locks it creates at most one ordinary updater-compatible installation order, with no user actor, no pilot, no backup prerequisite, no human attestation and no deliberate fault injection. The immutable managed event binds the exact registry, plan, target/source, organization, credential, survey and CI attempt. The standard remains 1255 and the ordinary order policy remains closed.

The same current Update credential is required for delivery, artifact authorization, download, activation and reports. The preactivation path rechecks the exact closed scope and durable source. Once activation begins, authenticated recovery and terminal reports remain independent of live startup/CI/survey availability, using the original immutable order and existing updater state machine. Historical proof remains verifiable without a current policy grant. Any earlier target attempt, changed high-water, failed or unavailable evidence, extra client, or changed scope denies a new automatic order; there is no blind retry or bypass. This does not implement a deliberate recovery exercise, selected rollback/reinstall cycles or functional browser evidence, nor authorize promotion. After machine-owned orders exist, a backend predating this machine history contract is not a compatible rollback target; preserve the machine-aware server for recovery/reconciliation. No frontend or approved client artifact changes.


**Backend rollback compatibility gate:** new machine-order creation is intentionally source-disabled in the first machine-history-compatible server. This source implements the complete execution path and can interpret and recover such orders, without authorizing one yet. Once the actual baseline is verified LIVE, enable new creation in a subsequent source change; a failed enabling deployment can then return to this compatible backend. The creation flag is never consulted for an already-persisted order's access, authenticated reporting, historical verification or recovery. No Render environment flag or operator release approval is introduced.


### Activate the verified machine-owned first installation (69F-I42C)

Direct runtime verification: PR 517 CI #2588, PostgreSQL #956 and archive audit #166 passed; main 3fcad5db7df4fb7bb1601943f168e9ef11ce2cfa CI #2589 passed. Render deployment dep-dc9fg4ivcj2c739pldqg was LIVE at 2026-12-04T17:29:12Z; durable retirement COMPLETE at 17:29:03Z and exact machine_installation_history_compatible_baseline at 17:31:20Z. The compatible predecessor may now read existing machine orders even if a subsequent enabling deployment rolls back. Enable creation in code, not environment. Original 1256 bytes remain unchanged.

Observe the actual durable machine order after commit and on later maintenance ticks, distinguishing a previous non-machine attempt, verified success, verified rollback and unresolved recovery. Bounded phases distinguish source CI, store, lock, admission, commit and receipt failures. Historical machine success and rollback evidence must match the immutable order-time Update credential. Do not turn natural recovery into proof of a deliberately exercised recovery. DB-backed tests exercise actual order creation, bad high-water/source CI, credential denial, updater admission, activation, success, rollback, recovery failure and recovery after removal of the new-creation permission. External CI, actual machine inventory and installed source observations are isolated fixtures for these tests; real runtime/physical evidence remains required.

No new order is retried once a target attempt exists. Neither a successful installation nor these CI tests is automatic release promotion or functional acceptance. No frontend or client bytes changed.


**I42C admission regression and observation continuity:** CI #2590 rejected the three new test cases because their expected diagnostic text did not match the actual fail-closed original release CI rejection. Match the exact existing denial, and extend transaction tests for no residual rejected order, wrong activation credential and immutable authenticated replay. A missing startup retirement proof now suppresses only new creation: the single-node internal runtime may still read and report existing machine-order outcomes. Regression tests exercise the actual caller dispatch and denial before external CI or order creation. No relaxation of release admission, recovery evidence or promotion gates.


### 69F-I42D: automatic rollback inventory after real machine installation

The immutable 1256 source contains server-stage, selected-local rollback and signed forward-reinstall code. Those protocol flags and reviewed pair sets remain closed: the existence of source code is not actual compatibility or execution evidence. The active revision 6 registry currently certifies only 1255 -> 1256. Rolling back to any other earlier retained/local release would require independently reviewed direct forward compatibility before an equal-high-water reinstall, not an assumption.

The periodic read-only qualifier now consumes the latest authenticated root survey for the actual installed 1256, after exact durable machine success, a quiescent complete fleet and retained-byte verification. It distinguishes Server-first candidates from local-only candidates, source trust and configured signer, reviewed pair, protocol gates and exact direct reentry. Missing local payload proof stays explicitly unverified until the existing privileged preparation protocol checks it. No human actor, new survey click, signer secret disclosure, order, permit, promotion, or frontend change. Survey receipts are invalidated by newer deployment and rollback journal activity, including closure on an older deployment; automatic survey refresh uses the same rule. The existing reconciliation result remains backward compatible. Tests cover server preference, older local source, missing direct edge, modified source manifest, wrong retained store, pre-install waiting, latest-batch denial and journal invalidation.


### 69F-I42E: history-compatible machine-owned selected Server rollback

PR 519 passed PR CI #2595 and main CI #2596. The actual first installation
of 1256 on the designated test client was authenticated as succeeded.
Add a separate internal machine request format to the existing selected-v2
preparation, approval, Server download and signing boundaries. Null actor
alone never grants authority: validate the exact immutable original machine
installation, client, credential, registry, rotation plan, 1256/1255 bundle
identities, current closed policy and expiry. The signer and local preparation
still use all existing proof gates. The human path retains a positive
authenticated user. Historical machine approval validation does not depend
on the new-creation flag. No new API or client bundle.

The new internal create path is intentionally closed in this compatibility
baseline. It reuses the authenticated latest root survey and one-attempt
journal; no actual rollback is ordered before exact signed machine
reinstallation admission, the approved pair and runtime recovery compatibility
are independently verified. Existing selected protocol flags remain unchanged.


### 69F-I42F: machine-owned signed reinstall and durable cycle coordinator

PR 520 passed CI #2597 and PostgreSQL #962. Live 519 observations confirmed
1256 and its exact authenticated inventory: Server 1255/1254, local-only
1252/1251/1250; only 1255 has the registered revision-6 direct reentry.
The configured signer matched the approved source trust. No physical
rollback has occurred.

Extend the immutable managed deployment format with a separate machine
reinstall authority and existing signed forward-reinstall binding. Reuse
the exact rollback closure, high-water, original installation, same Update
credential, actual latest root inventory, closed control, retained bytes,
source CI and durable slot. Existing first-installation history is kept
intact; two orders are permitted only as one first install and its distinct
bound reinstall. Permit issuance from ACTIVATING uses the exact bound
reinstall evidence; ordinary first-installation access remains preactivation.

The periodic coordinator reads the actual rollback and reinstallation
journals, stops on cancellation/failure/ambiguity, never repeats a committed
order, and commits under existing store/database locks. New rollback and
reinstall creation remain closed in this history-compatible baseline; no
generic signing flags, reviewed pair sets or frontend/client bytes changed.
Tests exercise separate authority, persistent bindings and baseline dispatch.


### 69F-I42G: scope the existing signed protocols to the exact machine transaction

Keep ordinary user preparation, signing, selected local/Server and exact
reinstall gates closed. A separate machine-only capability routes the already
bound selected-v2 operation through preparation, Server transfer, approval,
fencing, delivery and the exact signed reinstall. It never grants authority
from a null actor alone: the immutable machine order, original credential,
closed runtime proof, registered reverse edge, archive and trust checks remain
mandatory. The signing boundary additionally rejects any other client,
release identity, sequence or bundle hash. The fixed pair is a qualification
candidate, not a released human rollback pair or physical PASS. Existing
reconciliation routes remain independent of new creation.

The coordinator's two new-creation flags remain false until this complete
protocol dispatch is deployed and verified. No Render environment changes,
no client package rebuild, no human rollback flags or reviewed pair entries.


### 69F-I42H: enable the exact automatic Server rollback/reinstall transaction

PR 522 passed CI #2603, PostgreSQL #966, independent archive byte audit #169
and main CI #2604. Render deployed c24e54a4ec2645ffb614c3a14101c9c7699ceb4a
at 2026-12-04T19:28:30Z. Actual authenticated first installation was still
succeeded at 19:30:35Z, the compatible coordinator observed at 19:30:38Z,
and authenticated rollback inventory at 19:30:48Z.

Enable both one-attempt creation flags together. The locked rollback admission
now requires the pinned verified store and original release CI, checks the
authenticated source manifest, both retained artifact identities, the exact
registered return edge, and signer floors for BOTH 1255 and 1256 before
creating any rollback journal. Reinstall still needs actual closed rollback
and new root inventory, with immutable binding and issuance receipt. The
terminal coordinator state additionally verifies the complete chronological
selected rollback/reinstall chain. Bounded failure phases do not expose
raw data, credentials or signing material.

No general human flags, no pilot, no backup gate, no new client bundle.
The actual rollback and reinstallation must be observed before any PASS.


### 69F-I42I: independent cross-version stable dispatcher verification

The 1256 source commit contains the stable selected-rollback dispatcher and
exact high-water reinstallation helper. Older ordinary 1250/1251/1252/1254
source commits do not themselves contain the newer helper. Never infer a
direct update edge from a version number, a retained directory or the fact
that a historical chain exists.

Extend the existing independent next-rotation archive audit: download each
required approved archive once in that job, verify metadata, bytes, manifest
and source tree against the immutable reference, and capture only bounded
controller inputs from the same pinned inode. Include ordinary 1250/1251
in the dispatch review while preserving the original rotation proof scope.
Execute the pinned 1256 dispatcher in a separate unprivileged credential-free
step, with the actual approved manifests, exact snapshots, synthetic journal
and interpreter fixture. Exercise rollback activation, closure, forward
controller selection and activation resume for Server 1255/1254 and local
1252/1251/1250; deny changed closure. Qualification-only 1253 is excluded.

This is executable offline dispatcher evidence, not actual activation,
native runtime compatibility certification, direct forward edge, permission
or physical acceptance. No registry/candidate/source release mutation,
no new client package, no runtime changes, no frontend changes. The live
1256/1255 cycle proceeds independently. Use the resulting archive evidence
to decide the next necessary compatibility and qualification work.


### 69F-I42J: authenticated rollback discovery and bounded unstarted expiry recovery

Runtime c76bc2ea and d24841e0 recorded the original machine rollback as
pending from 2026-12-04T19:45:34Z through 19:58:50Z. Server access logs
showed repeated authenticated token requests but no managed rollback status
polls in that interval. The immutable 1256 source requires the host
CLIENTFLOW_MANAGED_ROLLBACK_PREPARATION_AUTO_START flag; its standard
controller service does not set it. Live host override has not been read.

For future approved client bytes, discovery on the authenticated centrally
gated endpoint is default-on, with explicit false override and no change to
existing journal recovery, server admission or signature validation.
Existing approved 1256 bytes are not rebuilt or altered by this source PR.
A one-time, exact host-service bootstrap may be needed on the test client.

The coordinator distinguishes waiting for client, expired request awaiting
client, cancellation awaiting acknowledgement, prepared, approved, fenced,
result and cleanup. Permit expiry does not release a reservation. Allow
only one new request on the exact original machine deployment after the
previous unstarted request's authenticated selected-expiry cleanup receipt.
No prepared/approved/fenced/signed/executed attempt can use this retry path.
Revalidate fresh survey, same Update identity and organization, retained
bytes, CI, return edge, signer and all original interlocks. Never retry
blindly or rewrite a prior journal. No generic human rollback flags change.


### 69F-I42M: runtime console-script long-path correction

Actual Viborg1 controller journal on 2026-12-04 from 20:14:35Z through
20:21:10Z repeatedly reported "Installeret runtime-entrypoint peger på
uventet Python: clientflow-status-agent". The active 1256 remained unchanged,
with 415 GB free and 1% inodes in use. Render observed full-size Server
artifact transfers but no successful preparation receipt. The source
rejects the exact pip/distlib three-line shell/Python header generated for
long interpreter paths. The deeply nested private Server candidate path
crosses the portable shebang length limit.

Normalize only the exact bundled staging interpreter's direct shebang or
canonical distlib wrapper; preserve the Python body, validate all console
entrypoint imports, retain immutable source-tree and runtime seals. Reject
other interpreters, flags, arbitrary shell content and malformed headers.
Verify the original RECORD hash and size against the two exact generated
headers during fresh reconstruction, preserving all other metadata and
historic comparison semantics. CI independently downloads verified approved
1255/1256 archives and compares short and intentionally long reconstruction
paths without GitHub credentials. This is not a live client acceptance.

The installed 1256 executable is immutable and does not inherit this source
fix. Never patch its sealed files, skip signature checks, forge cancellation
or force-release its claim. A corrected ordinary release and verified
admission path are needed unless a separately reviewed existing mechanism
can safely recover the client. The pending order must close through its
authenticated expiry/cleanup protocol first.


### 69F-I42O: corrected general 1257 source/build eligibility

PR 526 and main CI #2614 passed for 8551a121dbcf3952664707ffbb74f7e28d07ec26.
The immutable 1256 package does not contain the corrected runtime relocation
or default authenticated rollback discovery. Advance the source/build identity
to 1.4.7 / 1257 and extend the exact offline build and unsigned handoff gates
over the closed 1255 standard and registered 1256. Pin the retained registry,
catalog, approved predecessor, rollback trust and corrected client code.
Preserve the historical 1256 preflight and its immutable approval. The source
gate rejects altered pins, old identity reuse, or a pre-existing 1257 approval
record. The remote inventory gate still rejects duplicate release assets.

This stage authorizes only an unsigned reproducible candidate build after
exact-source green CI. It does not certify any direct update edge, grant
installation or signing permission, approve or register 1257, promote a
standard, retire artifacts, or change the frontend. The exact candidate must
still pass the required artifact compatibility and functional evidence gates.
The live 1256 rollback transaction must be reconciled via authenticated
receipts; do not bypass the pending operation or alter its sealed runtime.
No pilot, backup dependency or private staging is introduced.


### 69F-I42Q: automatic canonical unsigned build admission

After successful canonical CI on the current main push, the build dispatcher
verifies the triggering workflow identity, same repository, exact current main
SHA, clean checkout, source gate, handoff gate, immutable release inventory and
transport lock before dispatching only the existing release-build workflow.
The dispatch adds the exact source identity to its run title; the build itself
rechecks that identity and all original source/CI/byte checks. A serialized
admission checks the existing workflow run inventory and suppresses a second
automatic dispatch for the same release identity or an existing build of the
same source. A failed or ambiguous dispatch is not retried blindly. Historical
manual builds retain their original contract; deliberate engineering recovery
remains explicit. No untrusted PR checkout, artifact or cache is consumed by
the dispatcher. No new secret, Render setting, approval, signing, archive
publication, catalog mutation, installation, promotion or pilot is authorized.
The transport is pinned to the exact platform lock already used by successful
1256 build #63; both independent builders reverify its bytes. Direct artifact
compatibility and automatic technical approval remain separate gates.


### 69F-I42R: exact archived-source candidate preparation matrix

The independent read-only workflow resolves the successful canonical main
build run, verifies the exact unapproved handoff against its source checkout,
and independently downloads the six ordinary registered approved source
archives (1250, 1251, 1252, 1254, 1255, 1256), including the older local-only
identities. Qualification-only 1253 is excluded. It rechecks archive metadata,
bytes, manifest and source-tree evidence against the pinned references.
On an unprivileged Ubuntu 26.04 runner without API credentials, reconstruct
each approved runtime and execute the archived release-format and runtime
preparation implementation under that source's bundled Python. Verify that
the ordinary deployable gate still denies the unsigned candidate, then
exercise its format, embedded runtime artifacts and preparation separately
without staging or activating a client. Bind the report to source bundle
hashes, candidate SHA-256, canonical build run, source commit, audit commit
and security policy. A failed or missing result is not certification.

This measures package acceptance in explicit non-deployable test mode and
ordinary-path runtime preparation only. It does not certify direct activation,
wire/DB compatibility, persistent state migration, functional health,
failure recovery or the entire supported fleet. No approval, promotion,
rollback or deployment authority is produced. Any changed registered source
scope requires review; the matrix does not silently drop unsupported pairs
or imply that registered history is the complete support policy.


### 69F-I42U: real historical staging transactions

The existing preparation matrix additionally exercises actual historical
stage_bundle implementations against the exact approved predecessor and a
transient test-only envelope of the exact unsigned candidate. The canonical
byte transformation uses a CI-TEST-ONLY reference, with no signing or
registration; the envelope is destroyed inside the audit process and never
uploaded. The original candidate remains unsigned. The predecessor's active
pointer/state is explicitly a fixture. The original historical code checks
unsigned and wrong-hash rejection without durable state mutation, stages the
target, checks provenance, immutable target, predecessor preservation and
high-water, and repeats staging idempotently. 1250–1254 did not record the
later runtime seal; 1255–1256 must record it. Neither historical metadata nor
actual client state is changed. No activation, real health, authenticated
backend exchange, recovery, ordinary approval or deployment is claimed.
Only JSON evidence is uploaded.


### 69F-I42V: isolated historical activation and recovery transactions

Extend the existing exact-archive matrix after the six successful real staging
transactions. Reuse the ephemeral test envelope, historical transaction module,
real coordinator, manifest approval binding, durable state, active symlink and
materialized unit definitions. Simulate only the service manager/health boundary
in an unprivileged disposable filesystem, denying unexpected host commands.
Verify mismatched approval and coordinator denial before state mutation, inject
a target health failure, check real predecessor recovery and independent high-water,
then re-stage idempotently and execute a successful new test transaction. Verify
boot-enabling occurs only after the corresponding durable simulated-health record,
and the identity fixture remains unchanged. These results cannot certify actual
host health, authenticated backend exchange, full activation or direct forward
compatibility. No client, release, approval authority or frontend is modified.


### 69F-I42X: historical health exception compatibility

Matrix #3 (run 47504791204) failed with AttributeError for 1250, 1251 and
1252; 1254, 1255 and 1256 passed. Inspection of all six immutable source
implementations confirmed the first three raise TransactionError on service
health failure, and the latter three use HealthCheckError with failed_units.
The isolated fault injection now uses the exact historical exception contract,
checks object identity of the injected cause, and verifies the durable error
journal including the presence or absence of structured failed-unit evidence.
The historical health function also validates the real prepared tree in the
non-host Layout before the simulated service outcome. Unknown contracts fail
closed. No release bytes, runtime, registry, approval authority or workflow
are changed. Rerun the same matrix against build 64; do not rebuild 1257.


### 69F-I42Z/A: approval dispatch and source ancestry; complete workflow runbook

The 1257 candidate source is 8e533d46b7698abaef57aab485ff2436fd1da780.
Technical approval #44 succeeded from reviewed later main 17ec9ecd666a9a255ec4b5fc11cd64b9ab7f654c.
The archive workflow historically required those two identities to be equal.
They are distinct: approval uses an exact source checkout and an immutable
handoff. Require same-repository successful main approval, exact Git ancestry,
unchanged canonical approval workflow definition, green CI for source,
approval dispatch and archive main, independent exact original build run,
and unchanged approval metadata/TAR/member verification. Never substitute
the newer dispatch SHA for the candidate source or rebuild the artifact.
The runbook records the complete workflow inventory, current evidence,
conditional and final-checkpoint tests, technical artifact approval versus
ordinary release readiness, and remaining closed verification/retention gates.


### 69F-I43A: independent corrected archive and rollback reconstruction

After the verified 1257 GitHub archive #15, extend the existing archive audit
with a fourth read-only job for exact 1255/1256/1257 TARs. Bind the distinct
approval-dispatch SHA, original build and archive run, tag and asset identity,
revalidate historic reference rows, and derive the 1257 manifest/source-tree
digests from actual downloaded bytes. Verify runtime library and release-format
code match the frozen 1257 source before executing independent short/deep
reconstruction without API credentials. Persist JSON evidence only; no
registry, catalog, distribution, activation, retention, or approval authority.
The current unpromoted 1256 predecessor makes the ordinary successor plan
inapplicable until reviewed closed correction handling is implemented.


### 69F-I43C: closed correction review

The independent 1257 archive evidence and 69F-I43B live preflight are pinned
as historical review inputs. The closed correction compiler preserves stable
1255 and installed 1256, proposes the exact three-package 1255/1256/1257
contract and distinct closed revision 7, and preserves every prior archive
row. Current registry, catalog and authority remain unchanged. The ordinary
rotation executor requires a promoted predecessor and is deliberately not
reused as an authorization bypass. The distinct correction review checks
fresh archive evidence in the existing audit workflow; no physical success,
ordinary compatibility or live execution is claimed. See the runbook for
remaining crash-safe rebind, rotation and machine-scope gates.


### 69F-I43D: closed correction transaction

The correction filesystem transaction uses the reviewed old control revision
through its immutable terminal receipt. The new revision is bound only by an
exact PostgreSQL compare-and-swap under the same caller-owned filesystem and
DB authority scope after the receipt and recovery copies are verified.
An already rebound state is strictly inspection-only; no journal is rewritten.
An interrupted filesystem operation can restore the original state before
forward completion. Unknown or inconsistent states fail closed. Runtime
startup and fresh locked authority integration are not enabled in this commit;
physical installation, rollback, retirement and promotion remain separate.


### 69F-I43E: correction startup and peer transaction

The single-node entrypoint now recognizes a source-pinned correction mode.
Root verifies real file and receipt evidence under mount/store exclusion;
the local display_app peer owns relation locks and the revision CAS. Commit
is a separate exact receipt-bound request following root re-verification.
No process-local environment proof can enable the source-disabled correction.
Predecessor restore and already committed restart are distinct. See runbook
for the outstanding extended-outage and machine scope admission gates.

The first machine installation now selects the exact installed-source policy
and preserves separate immutable historical bindings. No new correction order
can be created while its source flag is false. Do not reuse the original
1256 rollback or reinstall scope for 1257. Both the correction startup and
first-install creation gates remain explicitly disabled.

## 69F-I43F — closed correction recovery and rollback/reinstallation scope

The existing root-owned exact rotation intent or forward completion receipt
distinguishes restart recovery from new admission. Resume revalidates the
actual staged, parked and active bytes and exact closed control under the
existing filesystem and PostgreSQL locks; current security policy,
quiescence and durable installed identity remain required. Only a genuinely
new transaction requires a fresh online authenticated survey and independent
archive download. An absent, conflicting or invalid journal/receipt never
authorizes offline initial admission; a stage-only interruption without a
journal must obtain fresh evidence before continuing.

The machine-owned Server rollback and equal-high-water reinstallation use
the exact 1256 -> 1257 engineering edge, not the structural 1255 -> 1257
stable edge. The original 1255 -> 1256 order identity remains valid for
historical reconciliation. The distinct 1257 archive reference adds the
verified asset from independent archive audit 47516737122, job 145663848159,
without modifying historic rows. All ordinary human rollback/update gates,
the current registry, and both source-disabled corrective activation and
first-install flags remain unchanged pending live verification. This is
implementation awaiting CI and live proof, not physical qualification or
permission to open ordinary release authority.

## 69F-I43G — activation-compatible audit, runtime observation and live preflight

Historical 1254/1255/1256 archive, dispatcher and reconstruction checks use
their exact frozen registry identities after the closed corrective registry
switch. They reject any other successor or open authority; historical
verification cannot become live rollback authorization. Generic archive
verification checks the distinct 1257 approval-dispatch commit against
the pinned candidate identity.

Periodic machine observation now selects the exact closed correction scope,
the actual 1256 engineering source and the 1257 target. Historical runtime
observation remains unchanged. No check certifies a missing physical
operation or claims an ordinary compatibility edge.

On the history-compatible deployed predecessor, the read-only Render
preflight runs as display_app with the exact deployed commit:

```sh
gosu display_app env DATABASE_URL="postgresql:///display?host=/run/display-postgres" \
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="/opt/display/backend:/opt/display" \
  python /opt/display/scripts/clientflow_closed_correction_preflight.py \
  --expected-commit "$RENDER_GIT_COMMIT"
```

It verifies the exact old and proposed bindings, retained store, capacity,
closed DB dependencies, current authenticated survey and exact release
source CI. It emits only bounded observations and PASS_NOT_AUTHORIZED.
It must not be used as an execution grant; initial rotation still repeats
fresh checks under root/store/DB execution locks. No source flag, active
registry, catalog, release bytes or ordinary distribution authority is
changed in this history-compatible package. Do not claim physical 1257
qualification until the actual installation and rollback/recovery pass.

## 69F-I43I — closed corrective 1257 activation

Authenticated Render preflight 69F-I43H passed on 2026-12-05 at
14:04:55.683343 UTC, exact live predecessor 9925c68be503df3727a330b35d61ebb1830d6c6d.
The actual physical client 3 was installed on 1256 at high-water 1256,
with 11 local releases; server had 1254/1255/1256, control revision 6
and stable 1255. Available bytes 1083936768 exceeded the required
291395584. Original release source CI run 47424812525 passed.
The bounded historical observation is recorded in
docs/CLIENTFLOW_1257_LIVE_PREFLIGHT.json; it is not an execution token.

This source change publishes only the exact closed corrective registry
08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b and enables the root correction and exact client-3 installation
gates. It leaves the standard catalog, all ordinary control flags,
historical approvals, immutable archive bytes and signing trust unchanged.
The root coordinator must repeat fresh inventory, DB and byte checks
under its startup fences. It rotates to active server 1255/1256/1257,
commits the exact revision-7 control CAS and exports its process-local
proof only after the durable receipt and transaction commit. Automatic
first-install admission separately requires the new authenticated survey,
exact source CI, verified store and startup proof; server rollback and
reinstallation remain exact machine transactions.

Merge only after all PR workflows pass and verify green main CI. Deploy
the exact merge commit from main. Do not manually edit the database,
replace TARs or run a second coordinator. If startup denies initial
admission before durable intent, restore the verified predecessor runtime
and obtain new authenticated evidence; never extend survey expiry or
override security. After a durable forward completion use the corrective
runtime to resume the CAS; do not roll back to the old backend. Inspect
actual startup receipt, database control, active store and client order
before claiming success. Do not delete parked recovery bytes manually.
The active three-release store is not proof of retirement of all aliases.

Historical revision-6 tests select the pinned old registry explicitly;
the real revision-7 source activation has separate regression tests and
the real single-node candidate still has its fail-closed startup test.
No physical acceptance, local rollback, general compatibility certification
or ordinary Update/Rollback authority is granted by this source change.

### 69F-I45B: distinct cache-safe source candidate

Prepare 1.4.8 / 1258 on the exact closed revision-7 baseline (stable
1255; retained 1255, 1256, 1257). Keep historical 1257 source and archive
immutable. Reuse PR 544's permanent bytecode prevention and exact
preparation-seal verification. Preserve historical handoff contracts and
require a separately pinned 1258 source preflight, duplicate-build denial,
exact green push CI, automatic unsigned build admission, and the archive
candidate matrix with the additional real approved 1257 source row.

This is source/build readiness only. No ordinary release approval,
registration, activation, rollback, retirement, signing change, Render
deployment or physical acceptance follows from this source change. Record
actual artifact identities and results before the next authorization step.

## I335 — consolidated source handoff
Use the [current runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md), [workflow inventory](docs/GITHUB_WORKFLOWS.md) and [documentation index](docs/CLIENTFLOW_DOCUMENTATION_INDEX.md). Source identity, build/matrix/approval/archive, closed successor and recovery/local-pair registration, fresh Render observation, deployment and physical qualification are separate steps. No candidate identity or documentation edit authorizes any of them. Historical commands must be reconciled against the exact currently reviewed executable gate before use.
