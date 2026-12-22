import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import { normalizeClientflowReleaseCatalog, selectableClientflowUpdateReleases, compatibleClientflowUpdateReleases, managedUpdateNotice } from "../src/pages/clientdetailspage/clientflowCatalogOptions.mjs";
import { updateCountValue } from "../src/utils/controlRoomReadValues.mjs";

const infoSource = fs.readFileSync(
  new URL("../src/pages/clientdetailspage/ClientDetailsInfoSection.jsx", import.meta.url),
  "utf8",
);
const readPrimitivesSource = fs.readFileSync(
  new URL("../src/pages/clientdetailspage/ControlRoomReadPrimitives.jsx", import.meta.url),
  "utf8",
);
const apiSource = fs.readFileSync(new URL("../src/api/api.js", import.meta.url), "utf8");
const auditSource = fs.readFileSync(
  new URL("../src/pages/adminpages/AuditLog.jsx", import.meta.url),
  "utf8",
);

test("Control Room offers only backend-reviewed managed targets, not historical version selection", () => {
  assert.match(infoSource, /managedPreview\.target_version/);
  assert.match(infoSource, /target=\{targetVersionLabel \|\| "—"\}/);
  assert.doesNotMatch(infoSource, /Bekræft ClientFlow-nedgradering|legacyStandardEligible|setSelectedVersion/);
  assert.match(infoSource, /managedPreview\.requires_reboot === true/);
  assert.match(infoSource, /kræver én kontrolleret genstart efter grøn ClientFlow-activation/);
  assert.match(infoSource, /Verificér reconnect efter reboot/);
});

test("Historical direct update API is removed; status and cancellation remain", () => {
  assert.doesNotMatch(apiSource, /requestClientflowDeployment/);
  assert.doesNotMatch(infoSource, /requestClientflowDeployment|executeClientFlowUpdate/);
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

test("Control Room requires explicit review and password for managed orders", () => {
  assert.match(infoSource, /void reviewStandardUpdate\(\)/);
  assert.match(infoSource, /!standardIntent \|\| !standardPassword/);
  assert.match(infoSource, /password: standardPassword/);
  assert.match(infoSource, /Genbekræft din adgangskode/);
  assert.doesNotMatch(infoSource, /executeClientFlowUpdate|confirmClientFlowUpdate|updateReasonDialog/);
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
  assert.match(infoSource, /!releaseCatalog \|\| !managedEligible \|\| recoveryGateLoading/);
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
  assert.match(infoSource, /void reviewStandardUpdate\(\)/);
  assert.match(infoSource, /if \(disabled \|\| !managedEligible \|\| standardRequest.current\) return/);
  assert.match(infoSource, /const path = "\/api\/clientflow\/standard-deployments\/managed"/);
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
  assert.doesNotMatch(infoSource, /compatibleClientflowUpdateReleases|selectableReleases/);
});

test("managed update presentation never derives a denial from the closed public catalog", () => {
  const base = { catalogReady:true, managedEligible:false,
    isSuperadmin:true, clientOnline:true, installedVersion:"1.4.1", inProgress:false };
  assert.equal(managedUpdateNotice({...base, managedEligible:true, previewState:{phase:"denied"}}), null);
  assert.equal(managedUpdateNotice({...base, previewState:{phase:"loading"}}).retry, false);
  assert.equal(managedUpdateNotice({...base, previewState:{phase:"denied", code:"client_not_ready"}}).retry, true);
  assert.equal(managedUpdateNotice({...base, previewState:{phase:"error"}}).text, "Opdateringskontrollen kunne ikke indlæses");
  assert.equal(managedUpdateNotice({...base, clientOnline:false}).retry, false);
  assert.equal(managedUpdateNotice({...base, isSuperadmin:false}).retry, false);
  assert.equal(managedUpdateNotice({...base, inProgress:true}), null);
  assert.doesNotMatch(infoSource, /standardBaseline|legacyStandardEligible|selectableReleases/);
  assert.equal((infoSource.match(/<UpdateSummary\b/g) || []).length, 3);
  assert.match(infoSource, /managedPreview\.requires_reboot === true/);
  assert.match(infoSource, /deployment\?\.requires_reboot === true/);
});


test("compact update summaries preserve real guards, unknown counts and explicit refresh", () => {
  // The actual ordinary cards delegate their read-only value display to
  // the shared primitive. Keep both the delegation and the original guard
  // under test rather than looking for the old inline JSX.
  assert.match(infoSource, /<ControlRoomUpdateValues installedLabel=\{installedLabel\} installed=\{installed\}\s+targetLabel=\{targetLabel\} target=\{target\} statusColor=\{statusColor\}/);
  const values = readPrimitivesSource.slice(
    readPrimitivesSource.indexOf("export function ControlRoomUpdateValues("),
    readPrimitivesSource.indexOf("export function ActiveNetworkFields("),
  );
  assert.match(values, /const hasTarget = target !== null && target !== undefined && target !== "—";/);
  assert.match(values, /hasTarget && <Box/);
  assert.match(values, /\{target\}<\/Box>/);
  assert.match(infoSource, /!disabled \|\| inProgress \|\| starting \|\| polling/);
  assert.match(infoSource, /isSuperadmin && \(!disabled \|\| inProgress \|\| starting\)/);
  // Both Ubuntu and firmware cards use the exact shared count conversion.
  assert.equal((infoSource.match(/target=\{updateCountValue\(updateCount\)\}/g) || []).length, 2);
  assert.equal(updateCountValue(null), "Ukendt");
  assert.equal(updateCountValue(0), 0);
  assert.equal(updateCountValue(3), 3);
  assert.match(infoSource, /setRefreshRevision\(value => value \+ 1\)/);
  assert.match(infoSource, /lastRefreshRevision.current !== refreshRevision/);
  const base = {catalogReady:true, managedEligible:false, isSuperadmin:true, clientOnline:true, installedVersion:"1.4.4", inProgress:false};
  assert.deepEqual(managedUpdateNotice({...base,previewState:{phase:"denied",code:"policy_closed"}}), {text:"Ingen tilgængelig opdatering",retry:false});
  assert.deepEqual(managedUpdateNotice({...base,previewState:{phase:"denied",code:"incompatible_source"}}), {text:"Ingen kompatibel opdatering",retry:false});
  assert.equal(managedUpdateNotice({...base,previewState:{phase:"denied",code:"release_control_unavailable"}}).retry,true);
});
