import test from "node:test";
import {networkConnectionLabel, networkStatusLevel, fullscreenDiagnosticRow, criticalServiceRows, formatUptime, formatDiagnosticDate} from "../src/utils/controlRoomReadValues.mjs";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  browserStatusTone,
  calendarRebootIsActionable,
  currentClientState,
  currentClientStateTone,
  ubuntuInventoryView,
  ubuntuInstallAllowed,
  firmwareInventoryView,
  livestreamDiagnosticsView,
  diagnosticServiceLevel,
  defaultClientflowTarget,
} from "../src/utils/controlRoomPresentation.mjs";

const detail = readFileSync(new URL("../src/pages/clientdetailspage/ClientDetailsPage.jsx", import.meta.url), "utf8");
const diagnostics = readFileSync(new URL("../src/pages/clientdetailspage/ClientDetailsInfoSection.jsx", import.meta.url), "utf8");
const readPrimitives = readFileSync(new URL("../src/pages/clientdetailspage/ControlRoomReadPrimitives.jsx", import.meta.url), "utf8");
const readValues = readFileSync(new URL("../src/utils/controlRoomReadValues.mjs", import.meta.url), "utf8");
const machineRead = readFileSync(new URL("../src/qualification/MachineBrowserReadOnly.jsx", import.meta.url), "utf8");
const listing = readFileSync(new URL("../src/pages/ClientInfoPage.jsx", import.meta.url), "utf8");

test("header shows only non-normal current action, not historic successful events", () => {
  assert.equal(currentClientState("normal"), null);
  assert.equal(currentClientState("approved"), null);
  assert.equal(currentClientState("rebooting"), "rebooting");
  assert.equal(currentClientStateTone("rebooting"), "warning");
  assert.equal(currentClientStateTone("error"), "error");
  const topbar = detail.slice(detail.indexOf("function ControlRoomTopbar"), detail.indexOf("function SectionTitle"));
  assert.match(topbar, /currentClientState\(clientState\)/);
  assert.match(topbar, /\{currentState && \(/);
  assert.doesNotMatch(topbar, /last_power_event|formatPowerEventLabel|powerEventColor/);
  assert.match(diagnostics, /title: "Lifecycle \/ strøm"/);
  assert.match(diagnostics, /label: "Seneste hændelse", value: lifecycleEventLabel/);
});

test("browser color is honest for disconnected, unknown, error and verified OK", () => {
  assert.equal(browserStatusTone(false, "green", "Chrome kører"), "default");
  assert.equal(browserStatusTone(true, "green", "Browserstatus ukendt"), "default");
  assert.equal(browserStatusTone(true, "green", "stale"), "default");
  assert.equal(browserStatusTone(true, "green", "Chrome kører"), "success");
  assert.equal(browserStatusTone(true, "orange", "Starter"), "warning");
  assert.equal(browserStatusTone(true, "red", "Fejl"), "error");
  assert.equal(browserStatusTone(true, "blue", "Aktiverer"), "info");
  assert.equal(browserStatusTone(true, null, "Chrome kører"), "default");
  assert.match(detail, /browserStatusTone\(clientOnline, client\?\.chrome_color, browserLabel\)/);
  assert.match(listing, /browserStatusTone\(isOnline, browserColor, browserStatus\)/);
  assert.doesNotMatch(listing.slice(listing.indexOf("const ClientStatusCell"), listing.indexOf("const ClientHealthCell")), /:\s*"success";/);
});

test("calendar status warns only about current pending or failure; history is retained", () => {
  assert.equal(calendarRebootIsActionable({ state: "completed", source: "calendar" }), false);
  assert.equal(calendarRebootIsActionable({ state: "not_scheduled" }), false);
  assert.equal(calendarRebootIsActionable({ state: "pending" }), true);
  assert.equal(calendarRebootIsActionable({ state: "error" }), true);
  assert.equal(calendarRebootIsActionable(null), false);
  assert.match(detail, /calendarRebootIsActionable\(client\?\.calendar_daily_reboot\)/);
  assert.match(diagnostics, /label: "Kalendergenstart", value: dailyReboot.label/);
});

test("diagnostics prioritizes issues and preserves all details behind accessible disclosures", () => {
  assert.match(diagnostics, /const \[showOverviewDetails, setShowOverviewDetails\] = React.useState\(false\)/);
  assert.match(diagnostics, /aria-expanded=\{showOverviewDetails\}/);
  assert.match(diagnostics, /showOverviewDetails && \(/);
  assert.match(diagnostics, /overviewSections.map\(renderSection\)/);
  assert.match(diagnostics, /aria-expanded=\{showTechnicalDetails\}/);
  assert.match(diagnostics, /technicalSections.map\(renderSection\)/);
  assert.match(diagnostics, /serviceSummary.unverified > 0/);
  assert.match(diagnostics, /Synlig for superadministratorer og brugere med Se-adgang/);
  assert.match(diagnostics, /const canViewDiagnostics = isSuperadmin \|\| isViewer/);
  assert.equal((diagnostics.match(/\{ label: "Diagnostik opdateret"/g) || []).length, 0);
});

test("mobile client overview preserves access to all data with discoverable scrolling", () => {
  assert.match(listing, /Oversigten kan rulles vandret/);
  assert.match(listing, /WebkitOverflowScrolling: "touch"/);
  assert.match(detail, /overflowWrap: "anywhere"/);
  assert.match(detail, /maxWidth: "100%", minWidth: 0/);
});


test("System, Network and Diagnostics retain technical details without false current status", () => {
  assert.match(diagnostics, /Tekniske driftsoplysninger/);
  assert.match(diagnostics, /NetworkPanel client=\{client\} clientOnline=\{clientOnline\}/);
  assert.match(diagnostics, /<NetworkConnectionHeading client=\{client\} clientOnline=\{clientOnline\}/);
  assert.match(readValues, /Senest rapporteret · ikke aktuel/);
  assert.match(diagnostics, /Tekniske netværksoplysninger/);
  assert.match(diagnostics, /onlineValue !== true && onlineValue !== false/);
  assert.ok(diagnostics.indexOf("Kræver opmærksomhed") < diagnostics.indexOf("summaryCards.map(renderSummaryCard)"));
  assert.match(diagnostics, /Faktiske ClientFlow-opdateringstrin/);
});


test("calendar rolls its seven-day view forward at midnight without another network timer", () => {
  assert.match(diagnostics, /calendarDayStart = startOfLocalDay\(now\)\.getTime\(\)/);
  assert.match(diagnostics, /const base = new Date\(calendarDayStart\)/);
  assert.match(diagnostics, /\[markedDays, calendarDayStart\]/);
});


test("Control Room overview distinguishes a failed inventory read from verified empty data", () => {
  assert.match(listing, /setClientListStatus\("error"\)/);
  assert.match(listing, /setClientListStatus\("ready"\)/);
  assert.match(listing, /Klientlisten kunne ikke opdateres/);
  assert.match(listing, /clientListStatus !== "ready" \? "Afventer verificeret klientliste\."/);
  assert.match(listing, /presence\?\.is_online === false/);
  assert.match(listing, /aria-expanded=\{trashExpanded\}/);
});

test("operational inventory never substitutes a stale legacy package count", () => {
  const client = { presence: { is_online: true }, ubuntu_updates_available: 69 };
  assert.equal(ubuntuInventoryView(client).count, null);
  const known = { ...client, ubuntu_update_inventory: { state: "known", update_count: 69 } };
  assert.equal(ubuntuInventoryView(known).label, "69 pakker klar");
  assert.equal(ubuntuInventoryView({ ...known, presence: { is_online: false } }).count, null);
  assert.equal(ubuntuInventoryView({ ...client, ubuntu_update_inventory: { state: "known", update_count: 0 } }).label, "Ingen opdateringer");
  assert.equal(ubuntuInventoryView({ ...known, ubuntu_update_inventory: { state: "stale", update_count: 69 } }).count, null);
});
test("missing and standby services are not falsely classified as failed", () => {
  assert.equal(diagnosticServiceLevel(null), "neutral");
  assert.equal(diagnosticServiceLevel("inactive", { expectedActive: false }), "ok");
  assert.equal(diagnosticServiceLevel("inactive"), "error");
  assert.equal(diagnosticServiceLevel("failed", { expectedActive: false }), "error");
  assert.equal(diagnosticServiceLevel("active", { online: false }), "neutral");
});
test("newer installed release never defaults to a downgrade", () => {
  const releases = [{version: "1.3.44"}];
  assert.equal(defaultClientflowTarget("1.4.0", "1.3.44", releases), "");
  assert.equal(defaultClientflowTarget("1.3.43", "1.3.44", releases), "1.3.44");
  assert.equal(defaultClientflowTarget("1.3.44", "1.3.44", []), "");
});


test("firmware inventory distinguishes zero, available, stale, offline and inconsistent evidence", () => {
  const base = { presence: { is_online: true, system: { is_online: true } },
    firmware: { supported: true, stale: false, error: null, update_count: 0, update_available: false } };
  assert.equal(firmwareInventoryView(base).count, 0);
  assert.equal(firmwareInventoryView(base).level, "ok");
  assert.equal(firmwareInventoryView({ ...base, firmware: { ...base.firmware, update_count: 3, update_available: true } }).count, 3);
  assert.equal(firmwareInventoryView({ ...base, firmware: { ...base.firmware, stale: true } }).count, null);
  assert.equal(firmwareInventoryView({ ...base, firmware: { ...base.firmware, update_count: 3 } }).count, null);
  assert.equal(firmwareInventoryView({ ...base, presence: { is_online: true, system: { is_online: false } } }).count, null);
  assert.equal(firmwareInventoryView({ ...base, firmware: null }).count, null);
});


test("Livestream diagnostics do not confuse process, generation and recent media", () => {
  const live = { generation_state: "running", generation_current: true, agent_fresh: true, producer_state: "running", media_recent: true };
  assert.equal(livestreamDiagnosticsView(live).level, "ok");
  assert.equal(livestreamDiagnosticsView(live).processLevel, "ok");
  assert.equal(livestreamDiagnosticsView({ ...live, media_recent: false }).level, "warn");
  assert.equal(livestreamDiagnosticsView({ ...live, agent_fresh: false }).processLevel, "neutral");
  assert.equal(livestreamDiagnosticsView({ ...live, generation_current: false, generation_state: "stopped" }).processLevel, "neutral");
  assert.equal(livestreamDiagnosticsView(null).level, "neutral");
  assert.match(diagnostics, /livestream-diagnostics/);
  assert.match(diagnostics, /window.setTimeout\(load, 30_000\)/);
  assert.doesNotMatch(diagnostics, /formatDiagnosticDate\(client\?\.livestream_last_segment\)/);
});


test("Control Room data panels, inner sections and fields have explicit distinct surfaces", () => {
  assert.match(diagnostics, /className="control-room-data-panel"/);
  assert.match(detail, /\.MuiCard-root\.control-room-data-panel[\s\S]*?rgba\(148,163,184,0\.36\)/);
  assert.match(diagnostics, /const sectionSx = [^\n]*rgba\(15,23,42,0\.72\)[^\n]*rgba\(148,163,184,0\.24\)/);
  assert.match(diagnostics, /MuiInputBase-root[^\n]*rgba\(2,6,23,0\.48\)/);
  assert.match(diagnostics, /Mui-focused \.MuiOutlinedInput-notchedOutline/);
});

test("diagnostics names unverified rows without converting them to errors or OK", () => {
  assert.match(diagnostics, /const unverifiedServiceRows = serviceRows\.filter/);
  assert.match(diagnostics, /!\["ok", "warn", "error"\]\.includes\(serviceLevels\[index\]\)/);
  assert.match(diagnostics, /unverifiedServiceRows\.map\(\(row\) => row\.label\)\.join/);
});


test("shared display theme distinguishes outer papers, fields and opaque dropdowns", () => {
  const theme = readFileSync(new URL("../src/theme.js", import.meta.url), "utf8");
  const layout = readFileSync(new URL("../src/utils/layoutStyles.js", import.meta.url), "utf8");
  assert.match(theme, /panelBorder: "rgba\(148,163,184,0\.30\)"/);
  assert.match(theme, /fieldBorder: "rgba\(148,163,184,0\.38\)"/);
  assert.match(theme, /MuiPaper:[\s\S]*?border: `1px solid \$\{colors\.panelBorder\}`/);
  assert.match(theme, /MuiMenu:[\s\S]*?background: "#172235"/);
  assert.match(theme, /MuiMenuItem:[\s\S]*?&\.Mui-selected/);
  assert.match(layout, /darkPagePanelSx = \{[\s\S]*?rgba\(148,163,184,0\.30\)/);
  for (const name of ["OrganizationAdministration", "AuditLog", "OperationalIncidents", "LivestreamOverview", "MaintenanceAdministration"]) {
    const page = readFileSync(new URL(`../src/pages/adminpages/${name}.jsx`, import.meta.url), "utf8");
    assert.match(page, /border: "1px solid rgba\(148,163,184,0\.30\)"/, name);
  }
  // Release administration has an intentionally stronger, shared local surface.
  const releasePage = readFileSync(new URL("../src/pages/adminpages/ClientFlowReleaseAdministration.jsx", import.meta.url), "utf8");
  const releaseSurface = readFileSync(new URL("../src/pages/adminpages/clientflowReleaseSurface.mjs", import.meta.url), "utf8");
  assert.match(releasePage, /const panelSx = releasePanelSx/);
  assert.match(releasePage, /sx=\{engineering \? \{\.\.\.pageShellSx,\.\.\.releaseFieldSx\} : releaseFieldSx\}/);
  assert.match(releaseSurface, /panelBorder: "#64748b"/);
  assert.match(releaseSurface, /fieldBorder: "#94a3b8"/);
  assert.match(releaseSurface, /border:\x601px solid \$\{releaseColors\.panelBorder\}\x60/);
  assert.match(diagnostics, /const BORDER = "rgba\(148, 163, 184, 0\.24\)"/);
  assert.match(detail, /"\.MuiCard-root\.control-room-data-panel"|& \.MuiCard-root\.control-room-data-panel/);
});


test("keyboard focus and explicit accessible names remain available", () => {
  const theme = readFileSync(new URL("../src/theme.js", import.meta.url), "utf8");
  const users = readFileSync(new URL("../src/pages/adminpages/UserAdministration.jsx", import.meta.url), "utf8");
  assert.match(theme, /MuiButtonBase:[\s\S]*?&\.Mui-focusVisible[\s\S]*?outline: "2px solid #7dd3fc"/);
  assert.match(theme, /a\[href\]:focus-visible, select:focus-visible/);
  assert.match(detail, /aria-label="Tilbage til Control Room"/);
  assert.match(listing, /aria-label="Kopiér"/);
  assert.equal((listing.match(/aria-label=\{`Fjern klient \$\{client\.name\}`\}/g) || []).length, 3);
  assert.match(listing, /aria-label=\{`Slet \$\{client\.name\} permanent`\}/);
  assert.match(diagnostics, /aria-label="Opdater diagnostik"/);
  assert.match(diagnostics, /aria-label="Kopiér"/);
  assert.match(users, /aria-label="Ryd søgning i audit-log"/);
  assert.match(users, /aria-label="Ryd brugersøgning"/);
  assert.match(users, /aria-label="Kopiér midlertidig adgangskode"/);
});

test("Ubuntu installation is enabled only with verified positive inventory and no active command", () => {
  const client = { id: 3, presence: { is_online: true }, ubuntu_update_inventory: { state: "known", update_count: 2 } };
  const opts = { clientOnline: true };
  assert.equal(ubuntuInstallAllowed(client, opts), true);
  assert.equal(ubuntuInstallAllowed(client, { ...opts, busy: true }), false);
  assert.equal(ubuntuInstallAllowed(client, { clientOnline: false }), false);
  assert.equal(ubuntuInstallAllowed({ ...client, presence: { is_online: false } }, opts), false);
  for (const inventory of [null, { state: "known", update_count: 0 }, { state: "stale", update_count: 2 },
    { state: "known", update_count: "2" }, { state: "known", update_count: 2, error: "APT" }]) {
    assert.equal(ubuntuInstallAllowed({ ...client, ubuntu_update_inventory: inventory }, opts), false);
  }
  const panel = diagnostics.slice(diagnostics.indexOf("function UbuntuUpdateControl("), diagnostics.indexOf("function FirmwareUpdateControl("));
  assert.match(panel, /const disabled = !ubuntuInstallAllowed/);
  assert.match(panel, /const startUbuntuUpdate = async \(event\) => \{[\s\S]*?if \(disabled\) return;/);
  assert.match(panel, /disabled=\{disabled\} type="button" onClick=\{startUbuntuUpdate\}/);
});


test("ordinary diagnostics and the restricted machine read share the same presentation without machine mutations",()=>{
  for (const name of ["ControlRoomDiagnosticRow","BrowserRefreshIntervalField"]) {
    assert.ok(readPrimitives.includes("export function "+name));
    assert.ok(diagnostics.includes("<"+name));
    assert.ok(machineRead.includes("<"+name));
  }
  assert.match(diagnostics,/sharedCriticalServiceRows\(client\)/);
  assert.match(diagnostics,/fullscreenDiagnosticRow\(client\)/);
  assert.match(machineRead,/restrictedControlRows\(control\)/);
  assert.match(machineRead,/<BrowserRefreshIntervalField[^>]*disabled proofKey="refresh_interval"\/>/);
  assert.doesNotMatch(readPrimitives,/fetch\(|useEffect\(|setTimeout\(|setInterval\(|AuthProvider|apiClient/);
  assert.doesNotMatch(readValues,/fetch\(|useEffect\(|setTimeout\(|setInterval\(|AuthProvider|apiClient/);
});


test("shared read values keep unknown/offline status distinct from a healthy report",()=>{
  assert.equal(networkConnectionLabel({network_status:"ok"},false),"Senest rapporteret · ikke aktuel");
  assert.equal(networkConnectionLabel({},true),"Ikke verificeret");
  assert.equal(networkConnectionLabel({network_status:"ok",network_has_connection:false},true),"Ingen forbindelse");
  assert.equal(networkStatusLevel({network_status:"ok",network_has_connection:false}),"error");
  assert.equal(fullscreenDiagnosticRow({browser_fullscreen:"windowed"}).level,"warn");
  assert.equal(fullscreenDiagnosticRow({}).level,"neutral");
  assert.equal(formatUptime(null),"ukendt");
  assert.equal(formatDiagnosticDate("invalid"),"ukendt");
  assert.equal(criticalServiceRows({}).find(row=>row.label==="Backend sync").value,undefined);
});


test("shared diagnostic copy control is explicitly bound and remains ordinary-only",()=>{
  assert.match(readPrimitives,/CopyControl: copyControl/);
  assert.match(readPrimitives,/const CopyControl = copyControl;/);
  assert.match(readPrimitives,/row\.copy && CopyControl \? <CopyControl value=\{value\}/);
  assert.match(diagnostics,/<ControlRoomDiagnosticRow[^>]*CopyControl=\{CopyButton\}/);
  assert.doesNotMatch(machineRead,/CopyControl=/);
});


test("ordinary private network and kiosk fields reuse local-only presentation without expanding hosted scope",()=>{
  assert.match(diagnostics,/<ActiveNetworkFields client=\{client\} CopyControl=\{CopyButton\}\/>/);
  assert.match(diagnostics,/<KioskUrlField value=\{form.kiosk_url\}/);
  assert.match(readPrimitives,/export function ActiveNetworkFields/);
  assert.match(readPrimitives,/export function KioskUrlField/);
  assert.doesNotMatch(machineRead,/<ActiveNetworkFields|<KioskUrlField/);
});
