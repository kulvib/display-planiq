import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import { normalizeClientflowReleaseCatalog, selectableClientflowUpdateReleases, compatibleClientflowUpdateReleases, managedUpdateNotice } from "../src/pages/clientdetailspage/clientflowCatalogOptions.mjs";

const infoSource = fs.readFileSync(
  new URL("../src/pages/clientdetailspage/ClientDetailsInfoSection.jsx", import.meta.url),
  "utf8",
);
const apiSource = fs.readFileSync(new URL("../src/api/api.js", import.meta.url), "utf8");
const auditSource = fs.readFileSync(
  new URL("../src/pages/adminpages/AuditLog.jsx", import.meta.url),
  "utf8",
);

test("Control Room only selects stable or supported ClientFlow releases", () => {
  const optionSource = fs.readFileSync(new URL("../src/pages/clientdetailspage/clientflowCatalogOptions.mjs", import.meta.url), "utf8");
  assert.match(optionSource, /\["stable", "supported"\]/);
  assert.match(optionSource, /release\.update_allowed === true/);
  assert.match(infoSource, /Seneste stabile/);
  assert.match(infoSource, /Bekræft ClientFlow-nedgradering/);
  assert.match(infoSource, /Begrundelse/);
  assert.match(infoSource, /selectedRelease\?\.requires_reboot === true/);
  assert.match(infoSource, /kræver én kontrolleret genstart efter grøn ClientFlow-activation/);
  assert.match(infoSource, /Verificér reconnect efter reboot/);
});

test("ClientFlow update request creates a canonical deployment", () => {
  assert.match(
    apiSource,
    /requestClientflowDeployment[\s\S]*\/api\/clients\/\$\{encodeURIComponent\(clientId\)\}\/clientflow-deployments[\s\S]*headers: authHeaders\(\{ "Content-Type": "application\/json" \}\)/,
  );
  assert.match(apiSource, /target_version: targetVersion/);
  assert.match(apiSource, /targetVersion\.toLowerCase\(\) === "latest"/);
  assert.match(infoSource, /targetVersion: resolvedSelectedVersion/);
  assert.match(apiSource, /confirm_downgrade: options\.confirmDowngrade === true/);
  assert.match(apiSource, /reason: options\.reason \|\| null/);
  assert.match(apiSource, /pre_first_activation_repair: options\.preFirstActivationRepair === true/);
  assert.match(apiSource, /getClientflowDeployments/);
  assert.match(apiSource, /getActiveClientflowDeployment/);
  assert.match(apiSource, /cancelClientflowDeployment/);
  assert.match(apiSource, /\/api\/clientflow\/releases/);
  assert.doesNotMatch(apiSource, /\/api\/clients\/\$\{clientId\}\/clientflow-update/);
});

test("canonical deployment events have Danish audit labels", () => {
  assert.match(auditSource, /clientflow_deployment_authorized/);
  assert.match(auditSource, /ClientFlow-deployment autoriseret/);
  assert.match(auditSource, /clientflow_deployment_cancelled/);
  assert.match(auditSource, /ClientFlow-deployment annulleret/);
  assert.match(auditSource, /ClientFlow-version bestilt \(historisk\)/);
});

test("Control Room confirms every deployment but requires human reason only for downgrade", () => {
  assert.match(infoSource, /setUpdateReasonDialogOpen\(true\)/);
  assert.match(infoSource, /buildClientflowUpdateRequest\(\{/);
  assert.match(infoSource, /await executeClientFlowUpdate\(\{ confirmDowngrade: isDowngrade, reason \}\)/);
  assert.match(infoSource, /disabled=\{\(isDowngrade && !updateReason\.trim\(\)\) \|\| starting \|\| inProgress \|\| disabled\}/);
  assert.match(infoSource, /\{isDowngrade && <TextField autoFocus fullWidth multiline minRows=\{3\} label="Begrundelse"/);
  assert.match(infoSource, /sourceVersion: installedVersion/);
  assert.match(infoSource, /Bekræft ClientFlow-opdatering/);
  assert.doesNotMatch(infoSource, /executeClientFlowUpdate\(\);/);
});


test("Control Room actually fetches the protected release catalog and fails closed on errors", () => {
  assert.match(infoSource, /const fetchCatalog = async \(\) => \{/);
  assert.match(infoSource, /normalizeClientflowReleaseCatalog\(await getClientflowReleases\(\)\)/);
  assert.match(infoSource, /if \(!cancelled\) setReleaseCatalog\(catalog\)/);
  assert.match(infoSource, /setReleaseCatalog\(null\)/);
  assert.match(infoSource, /setCatalogError\(err\?\.message/);
  assert.match(infoSource, /return \(\) => \{ cancelled = true; \}/);
  assert.match(infoSource, /\[clientId, catalogRetryKey\]/);
  assert.match(infoSource, /setCatalogRetryKey\(\(previous\) => previous \+ 1\)/);
  assert.match(infoSource, /!releaseCatalog \|\| \(!managedEligible && \(!selectedRelease \|\| sameVersionSelected\)\)/);
  assert.match(infoSource, /managedPreview\?\.client_id === Number\(clientId\)/);
  assert.match(infoSource, /validateManagedPreview\(data, Number\(clientId\), installedVersion\)/);
});

test("supported 1.3.39 update pilot is selectable while fresh-install-only and blocked versions are not", () => {
  const valid = normalizeClientflowReleaseCatalog({
    latest_stable: "1.3.38",
    releases: [
      { version: "1.3.38", status: "stable", update_allowed: false, install_modes: ["fresh_install"] },
      { version: "1.3.39", status: "supported", update_allowed: true, install_modes: ["in_place_update"], installable: false },
      { version: "1.3.40", status: "blocked", update_allowed: true, install_modes: ["in_place_update"] },
      { version: "1.3.41", status: "supported", update_allowed: true, install_modes: ["fresh_install"] },
      { version: "1.3.42", status: "supported", update_allowed: false, install_modes: ["in_place_update"] },
    ],
  });
  assert.deepEqual(selectableClientflowUpdateReleases(valid).map((release) => release.version), ["1.3.39"]);
  assert.deepEqual(selectableClientflowUpdateReleases(null), []);
  assert.deepEqual(selectableClientflowUpdateReleases({ releases: null }), []);
});

test("malformed or missing release catalog must be rejected, not interpreted as an empty success", () => {
  for (const invalid of [undefined, null, [], {}, { latest_stable: "1.3.38", releases: null },
    { latest_stable: "", releases: [] }]) {
    assert.throws(() => normalizeClientflowReleaseCatalog(invalid), /ugyldigt format/);
  }
});


test("1.4 Control Room uses the same standard order authority as administration", () => {
  assert.match(infoSource, /if \(standardBaseline\) \{ void reviewStandardUpdate\(\); return; \}/);
  assert.match(infoSource, /if \(standardBaseline \|\| !clientId/);
  assert.match(infoSource, /const path = "\/api\/clientflow\/standard-deployments" \+ \(policy \? "\/managed" : ""\)/);
  assert.match(infoSource, /apiClient\.get\(path \+ "\/availability"/);
  assert.match(infoSource, /validateOrderAvailability\(data, policy\)/);
  assert.match(infoSource, /apiClient\.post\(standardIntent\.path, body/);
  assert.match(infoSource, /verifyOrderResult\(data, targets, standardIntent\.authority\.target_release_id\)/);
  assert.match(infoSource, /managedPreview\.organization_id !== standardIntent\.organizationId/);
  assert.match(infoSource, /targets\[0\]\.expected_organization_id = standardIntent\.organizationId/);
  assert.match(infoSource, /target_release_id: standardIntent\.authority\.target_release_id/);
  assert.match(infoSource, /expected_bundle_sha256: standardIntent\.authority\.bundle_sha256/);
  assert.match(infoSource, /standardIntent\.clientId !== Number\(clientId\)/);
  assert.match(infoSource, /getActiveClientflowDeployment\(clientId\)/);
  assert.match(infoSource, /key=\{client\?\.id\}/);
  assert.match(infoSource, /clientOnline === true/);
  assert.match(auditSource, /clientflow_standard_deployment_authorized/);
});


test("Viborg1 on 1250 does not offer older non-rollback pilot releases", () => {
  const release = (version, source, extras = {}) => ({ version, status: "supported", update_allowed: true, install_modes: ["in_place_update"], rollback_allowed: false, min_current_version: source, max_current_version: source, ...extras });
  const catalog = { latest_stable: "1.3.44", releases: [release("1.3.44", "1.3.43", { status: "stable" }), release("1.3.46", "1.3.45"), release("1.3.47", "1.3.46")] };
  assert.deepEqual(compatibleClientflowUpdateReleases(catalog, "1.4.0"), []);
  assert.deepEqual(compatibleClientflowUpdateReleases(catalog, null), []);
  assert.deepEqual(compatibleClientflowUpdateReleases(catalog, "v1.3.46").map(r => r.version), ["1.3.47"]);
  assert.deepEqual(compatibleClientflowUpdateReleases({ releases: [release("1.4.1", "1.4.0")] }, "1.4.0").map(r => r.version), ["1.4.1"]);
  assert.deepEqual(compatibleClientflowUpdateReleases({ releases: [release("1.3.47", "1.4.0", { rollback_allowed: true })] }, "1.4.0").map(r => r.version), ["1.3.47"]);
  assert.deepEqual(compatibleClientflowUpdateReleases({ releases: [release("1.4.1", "invalid")] }, "1.4.0"), []);
  assert.match(infoSource, /compatibleClientflowUpdateReleases\(releaseCatalog, installedVersion\)/);
  assert.match(infoSource, /Ingen kompatible versioner/);
});

test("managed update presentation never derives a denial from the closed public catalog", () => {
  const base = { standardBaseline:true, legacyStandardEligible:false, managedEligible:false,
    isSuperadmin:true, clientOnline:true, installedVersion:"1.4.1", inProgress:false };
  assert.equal(managedUpdateNotice({...base, managedEligible:true, previewState:{phase:"denied"}}), null);
  assert.equal(managedUpdateNotice({...base, previewState:{phase:"loading"}}).retry, false);
  assert.equal(managedUpdateNotice({...base, previewState:{phase:"denied", code:"client_not_ready"}}).retry, true);
  assert.equal(managedUpdateNotice({...base, previewState:{phase:"error"}}).text, "Opdateringskontrollen kunne ikke indlæses");
  assert.equal(managedUpdateNotice({...base, clientOnline:false}).retry, false);
  assert.equal(managedUpdateNotice({...base, isSuperadmin:false}).retry, false);
  assert.equal(managedUpdateNotice({...base, inProgress:true}), null);
  assert.match(infoSource, /!standardBaseline && selectableReleases.length === 0/);
  assert.equal((infoSource.match(/<UpdateSummary\b/g) || []).length, 3);
  assert.match(infoSource, /managedPreview\.requires_reboot === true/);
  assert.match(infoSource, /deployment\?\.requires_reboot === true/);
});
