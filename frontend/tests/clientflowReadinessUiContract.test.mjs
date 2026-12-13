import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {criticalServiceDefinitions} from "../src/utils/controlRoomReadValues.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const REPO_ROOT = path.resolve(ROOT, "..");
const read = (relative) => fs.readFileSync(path.join(ROOT, relative), "utf8");

test("Display power is the primary frontend authority and copy is display-specific", () => {
  const page = read("src/pages/clientdetailspage/ClientDetailsPage.jsx");
  const actions = read("src/pages/clientdetailspage/ClientDetailsActionsSection.jsx");

  assert.match(page, /"display_power"/);
  assert.match(page, /displayPower=\{liveClient\?\.display_power \?\? client\?\.display_power \?\? null\}/);
  assert.match(actions, /displayPower = null/);
  assert.match(actions, /displayPowerKnown/);
  assert.match(actions, /label: "Sluk skærm"/);
  assert.match(actions, /label: "Tænd skærm"/);
  assert.doesNotMatch(actions, /label: "Sæt i dvale"/);
  assert.doesNotMatch(actions, /label: "Væk fra dvale"/);
});

test("Ubuntu action copy represents package installation, not a check-only action", () => {
  const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  assert.match(info, /Installer Ubuntu-opdateringer/);
  assert.doesNotMatch(info, /Tjek\/opdater Ubuntu/);
});

test("optional kiosk lockdown is a confirmed superadmin desired-state action", () => {
  const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  assert.match(info, /Kiosk lockdown/);
  assert.match(info, /desktop_lockdown_enabled/);
  assert.match(info, /desktop_lockdown_status/);
  assert.match(info, /apiUpdateClient\(client\.id, \{ desktop_lockdown_enabled: desktopLockdownEnabled \}\)/);
  assert.match(info, /Aktivér kiosk lockdown\?/);
  assert.match(info, /Deaktivér kiosk lockdown\?/);
  assert.match(info, /disabled=\{saving \|\| !isSuperadmin \|\| lockdownPending\}/);
  assert.match(info, /\["superadmin", "admin", "viewer"\]\.includes\(role\)/);
});

test("kiosk URL accepts a bare hostname and validates it as HTTPS", () => {
  const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  assert.match(info, /raw\.includes\(":\/\/"\) \? raw : `https:\/\/\$\{raw\}`/);
  const shared = read("src/pages/clientdetailspage/ControlRoomReadPrimitives.jsx");
  assert.match(info, /<KioskUrlField value=\{form\.kiosk_url\} onChange=\{setField\("kiosk_url"\)\} disabled=\{saving\} editable=\{canEditKioskUrlAndLocality\}/);
  const field = shared.slice(shared.indexOf("export function KioskUrlField("));
  assert.match(field, /label="Kiosk URL"/);
  assert.match(field, /disabled=\{disabled\|\|!editable\}/);
  assert.match(field, /Domæne uden scheme normaliseres til HTTPS/);
  assert.match(field, /HTTP er kun tilladt til localhost eller 127\.0\.0\.1/);
  assert.match(field, /Du har kun læseadgang til kiosk URL/);
});

test("diagnostic labels point to canonical units instead of obsolete agents", () => {
  const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  const shared = read("src/utils/controlRoomReadValues.mjs");
  const actual = info + "\n" + shared;
  assert.match(info, /sharedCriticalServiceRows\(client\)/);
  assert.match(actual, /Browser Guard/);
  assert.match(actual, /clientflow-browser-guard\.service/);
  assert.match(actual, /clientflow-terminal-agent\.service/);
  assert.match(actual, /clientflow-root-terminal-broker\.socket/);
  assert.match(info, /clientflow-remote-desktop-agent\.service/);
  assert.match(info, /clientflow-livestream-producer\.service/);
  assert.match(info, /clientflow-system-broker\.socket/);
  assert.doesNotMatch(actual, /clientflow_browser_guard\.service/);
  assert.doesNotMatch(actual, /clientflow_ubuntu_update\.service/);
  assert.doesNotMatch(actual, /clientflow_local_reboot_reporter\.service/);
  assert.doesNotMatch(actual, /clientflow_local_shutdown_reporter\.service/);
});

test("every ClientFlow systemd unit named by diagnostics exists in the canonical payload", () => {
  const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  const referencedUnits = [
    ...criticalServiceDefinitions.map(([, ,unit])=>unit),
    ...[...info.matchAll(/unit: "(clientflow[^"]+\.(?:service|socket|timer|target))"/g)].map(match=>match[1]),
  ];
  assert.ok(criticalServiceDefinitions.length >= 6);
  assert.ok(referencedUnits.length > 0);

  const systemdRoot = path.join(REPO_ROOT, "client", "systemd");
  const canonicalUnits = new Set(fs.readdirSync(systemdRoot));
  const missing = [...new Set(referencedUnits)].filter((unit) => !canonicalUnits.has(unit));
  assert.deepEqual(missing, []);
});

test("Browser Guard refresh policy is dynamically editable under Display configuration", () => {
  const info = read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  assert.match(info, /browser_refresh_interval_sec/);
  const shared=read("src/pages/clientdetailspage/ControlRoomReadPrimitives.jsx");
  assert.match(info, /<BrowserRefreshIntervalField value=\{form\.browser_refresh_interval_sec\}/);
  assert.match(info, /editable=\{canEditBrowserMaintenance\}/);
  assert.match(shared, /Automatisk browser refresh \(sek\.\)/);
  assert.match(shared, /0 = slået fra\. Ellers 60–86400 sekunder\./);
  assert.match(shared, /disabled=\{disabled \|\| !editable\}/);
  assert.match(info, /return \{ kiosk_url: kioskUrl, browser_refresh_interval_sec: refreshSeconds \}/);
  assert.match(info, /apiUpdateClient\(client\.id, payload\)/);
});
