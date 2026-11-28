import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { editConfigurationDraft, reconcileConfigurationDraft } from "../src/pages/clientdetailspage/configurationDraft.mjs";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const read = (relative) => fs.readFileSync(path.join(ROOT, relative), "utf8");

const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");

function configurationPanelSource() {
  const start = info.indexOf("function ConfigurationPanel(");
  const end = info.indexOf("\n\nfunction DiagnosticsPanel", start);
  assert.ok(start >= 0 && end > start, "ConfigurationPanel source must be discoverable");
  return info.slice(start, end);
}

test("configuration uses explicit domain actions instead of one mixed save", () => {
  const panel = configurationPanelSource();

  assert.doesNotMatch(panel, /Gem konfiguration/);
  assert.match(panel, /Gem stamdata/);
  assert.match(panel, /Skift klientnavn/);
  assert.match(panel, /Gem kioskvisning/);
  assert.match(panel, /Flyt organisation/);
  assert.match(panel, /saveLocality/);
  assert.match(panel, /saveClientIdentity/);
  assert.match(panel, /saveKioskDisplay/);
  assert.match(panel, /confirmOrganizationChange/);
});

test("each configuration domain calls only its canonical backend operation", () => {
  const panel = configurationPanelSource();

  assert.match(panel, /apiUpdateClient\(client\.id, \{ locality \}\)/);
  assert.match(panel, /apiRequestLocalHostnameChange\(client\.id, name\)/);
  assert.match(panel, /apiUpdateClient\(client\.id, payload\)/);
  assert.match(panel, /apiChangeClientOrganization\(client\.id, \{/);
  assert.match(panel, /apply_organization_standard_times: true/);
  assert.match(panel, /preserve_manual_times: true/);
});

test("kiosk lockdown is confirmed, asynchronous, and superadmin-write-only", () => {
  const panel = configurationPanelSource();

  assert.match(panel, /\["superadmin", "admin", "viewer"\]\.includes\(role\)/);
  assert.match(panel, /if \(!isSuperadmin \|\| saving\) return/);
  assert.match(panel, /apiUpdateClient\(client\.id, \{ desktop_lockdown_enabled: desktopLockdownEnabled \}\)/);
  assert.match(panel, /Aktivér kiosk lockdown\?/);
  assert.match(panel, /Deaktivér kiosk lockdown\?/);
  assert.match(panel, /desired state/);
  assert.match(panel, /Afventer klient/);
  assert.match(panel, /lockdownDrifted/);
  assert.match(panel, /Drift opdaget/);
  assert.match(panel, /Aktiv og verificeret på kiosk-brugeren/);
});

test("organization move has a dedicated confirmation boundary", () => {
  const panel = configurationPanelSource();

  assert.match(panel, /Flyt klient til anden organisation\?/);
  assert.match(panel, /Organisationens standardtider anvendes på eksisterende tændte dage/);
  assert.match(panel, /Denne handling gemmes separat fra øvrig klientkonfiguration/);
});

test("post-write refresh failure cannot masquerade as a failed mutation", () => {
  const panel = configurationPanelSource();
  assert.match(panel, /The domain mutation has already succeeded/);
  assert.match(panel, /await onSaved\?\.\(payload\)/);
});


test("configuration keeps rare sensitive fields closed and distinguishes queued actions from completed writes", () => {
  const panel = configurationPanelSource();
  assert.match(panel, /showPasswordFields, setShowPasswordFields\] = React.useState\(false\)/);
  assert.match(panel, /setCfadminPassword\(""\);[\s\S]*?setCfadminPasswordRepeat\(""\)/);
  assert.match(panel, /!isSuperadmin \|\| localManagementBusy/);
  assert.match(panel, /localManagementNeedsAttention && <Alert/);
  assert.doesNotMatch(panel, /LinearProgress|localManagementProgress/);
  assert.match(panel, /loading \|\| error \|\| !organizationDirty/);
  assert.match(panel, /try \{ await onRefresh\?\.\(\); \} catch \{\}/);
});

test("configuration groups independent actions and retains only edited draft fields", () => {
  const panel = configurationPanelSource();
  for (const title of ["Identitet og tilknytning", "Kiosk og browser", "Sikkerhed og lokal administration"]) {
    assert.ok(panel.includes(title));
  }
  assert.match(panel, /const form = \{ \.\.\.initialForm, \.\.\.draft \}/);
  assert.match(panel, /fields\.forEach\(\(field\) => delete next\[field\]\)/);
  assert.match(panel, /title="Browservedligeholdelse"/);
  assert.match(panel, /title="Lokal administrator"/);
  assert.match(panel, /localManagementReadError && <Alert/);
  assert.match(info, /commandResponse \? name : "local_management_" \+ name/);
  assert.doesNotMatch(info, /source\?\.local_management_status \?\? source\?\.status/);
  assert.match(info, /Ønsket Fra – endnu ikke verificeret/);
});

test("configuration draft preserves spaces and follows unrelated canonical fields", () => {
  const baseline = { name: "Viborg", locality: "Rum 1" };
  let draft = editConfigurationDraft({}, baseline, "name", "Viborg ");
  assert.equal(draft.name, "Viborg ");
  assert.equal(reconcileConfigurationDraft(draft, baseline), draft);
  draft = editConfigurationDraft(draft, baseline, "name", "Viborg 2");
  const refreshed = { name: "Viborg", locality: "Rum 3" };
  assert.deepEqual({ ...refreshed, ...reconcileConfigurationDraft(draft, refreshed) }, { name: "Viborg 2", locality: "Rum 3" });
  assert.deepEqual(reconcileConfigurationDraft(draft, { ...refreshed, name: "Viborg 2" }), {});
  assert.deepEqual(editConfigurationDraft(draft, baseline, "name", "Viborg"), {});
});
