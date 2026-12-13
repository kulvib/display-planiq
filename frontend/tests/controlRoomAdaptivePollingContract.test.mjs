import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = path.resolve(HERE, "..");
const read = (relativePath) => fs.readFileSync(path.join(FRONTEND_ROOT, relativePath), "utf8");

test("Control Room list uses DB-free realtime invalidation with bounded reconciliation polling", () => {
  const page = read("src/pages/ClientInfoPage.jsx");
  const api = read("src/api/api.js");
  const policy = read("src/utils/controlRoomPolling.mjs");

  assert.match(api, /export async function getControlRoomClients\(\{ signal \} = \{\}\)/);
  const controlRoomTransport = api.slice(
    api.indexOf("export async function getControlRoomClients({ signal } = {})"),
    api.indexOf("export async function createControlRoomRealtimeCapability(signal)"),
  );
  assert.match(controlRoomTransport, /\/api\/clients\/control-room-summary/);
  assert.match(controlRoomTransport, /cache: "no-store"/);
  assert.match(controlRoomTransport, /\n {4}signal,\n/);
  assert.match(page, /getControlRoomClients/);
  assert.match(api, /export async function createControlRoomRealtimeCapability\(signal\)/);
  assert.match(api, /export async function waitForControlRoomRealtime\(/);
  assert.match(api, /\/api\/clients\/control-room-realtime\/wait/);
  assert.match(page, /createControlRoomRealtimeCapability/);
  assert.match(page, /waitForControlRoomRealtime\(capability, generation, 25\)/);
  assert.match(page, /requestControlRoomRealtimeWait\(capability, generation, timeoutSeconds, scope\.signal\)/);
  assert.doesNotMatch(page, /getMyClients/);
  assert.match(policy, /return clientListNeedsFastPolling\(items, nowMs\) \? 10_000 : 60_000/);
  assert.match(page, /clientListPollDelay/);
  assert.match(policy, /clientListNeedsFastPolling/);
  assert.match(policy, /PENDING_ENROLLMENT\.has\(status\)/);
  assert.match(page, /ca\.approval_ready_at !== cb\.approval_ready_at/);
  assert.match(page, /ca\.approval_ready_boot_id !== cb\.approval_ready_boot_id/);
  assert.match(page, /label: "Klar til godkendelse"/);
  assert.match(page, /label: "Afventer reboot"/);
  assert.match(policy, /pendingAction && pendingAction !== "none"/);
  assert.match(policy, /BUSY_CLIENT_LIST_CHROME_STEPS\.has\(chromeStep\)/);
  assert.match(page, /ca\.chrome_status !== cb\.chrome_status/);
  assert.match(page, /ca\.chrome_color !== cb\.chrome_color/);
  // The server remains authoritative for the reported browser status and
  // countdown deadline; local ticking must never introduce 1s backend polling.
  const statusCell = page.slice(page.indexOf("const ClientStatusCell"), page.indexOf("const ClientHealthCell"));
  assert.match(statusCell, /const countdown = client\?\.browser_countdown/);
  assert.match(statusCell, /receiveBrowserCountdown\(countdown, Date\.now\(\)\)/);
  assert.match(statusCell, /const browserStatus = String\(/);
  assert.match(statusCell, /formatBrowserCountdownStatus\(snapshot, clockMs\)/);
  assert.match(statusCell, /client\?\.chrome_status \|\| "Browserstatus ukendt"/);
  assert.match(statusCell, /window\.setInterval\([\s\S]*?250\)/);
  assert.match(statusCell, /return \(\) => window\.clearInterval\(timer\)/);
  assert.doesNotMatch(statusCell, /getControlRoomClients\(|getChromeStatus\(|fetch\(/);
  assert.match(page, /label = `\$\{onlineText\} \/ \$\{stateText\} \/ \$\{browserStatus\}`/);
  assert.match(policy, /client\?\.pending_reboot === true/);
  assert.match(policy, /client\?\.pending_shutdown === true/);
  assert.match(policy, /client\?\.pending_os_update === true/);
  assert.match(policy, /const ACTIVE_STATES = new Set\(\["wakeup", "rebooting", "updating"\]\)/);
  assert.doesNotMatch(page, /state !== "normal" && state !== "approved"/);
  assert.match(page, /window\.setTimeout\(async \(\) =>/);
  assert.doesNotMatch(page, /setInterval\([^\n]*fetchClients/);
});

test("Client detail uses realtime invalidation with 5s active and 60s reconciliation fallback", () => {
  const details = read("src/pages/clientdetailspage/ClientDetailsPage.jsx");

  assert.match(details, /CHROME_STATUS_ACTIVE_POLL_MS = 5000/);
  assert.match(details, /CHROME_STATUS_IDLE_POLL_MS = 60000/);
  assert.match(details, /chromeStatusNeedsFastPolling/);
  assert.match(details, /createControlRoomRealtimeCapability/);
  assert.match(details, /waitForControlRoomRealtime\(capability, generation, 25\)/);
  assert.match(details, /requestControlRoomRealtimeWait\(capability, generation, timeoutSeconds, scope\.signal\)/);
  assert.match(details, /\["wakeup", "rebooting", "updating"\]\.includes\(state\)/);
  assert.doesNotMatch(details, /state !== "normal" && state !== "approved"/);
  assert.match(details, /hotPollFastUntilRef\.current = Date\.now\(\) \+ ACTION_POLL_MAX_MS/);
  assert.match(details, /hotPollWakeRef\.current\(\)/);
  assert.match(details, /Date\.now\(\) < hotPollFastUntilRef\.current/);
  assert.match(details, /\? CHROME_STATUS_ACTIVE_POLL_MS\s*:\s*CHROME_STATUS_IDLE_POLL_MS/);
  assert.match(details, /window\.addEventListener\("focus", wakeWhenVisible\)/);
  assert.match(details, /document\.addEventListener\("visibilitychange", wakeWhenVisible\)/);
});

// Execute the real production polling predicate, not a copied implementation.
test("lockdown transitions use the shared active polling cadence and stable drift does not create permanent fast polling", () => {
  const details = read("src/pages/clientdetailspage/ClientDetailsPage.jsx");
  const start = details.indexOf("function chromeStatusNeedsFastPolling(data) {");
  const end = details.indexOf("\n}\n", start);
  assert.ok(start >= 0 && end > start);
  const predicate = new Function("BUSY_CHROME_STEPS", details.slice(start, end + 2) + "\nreturn chromeStatusNeedsFastPolling;")(new Set());
  for (const status of ["pending", "applying", "rolling_back"]) assert.equal(predicate({ desktop_lockdown_status: status }), true);
  for (const status of ["applied", "disabled", "drifted", "error", "unknown"]) assert.equal(predicate({ desktop_lockdown_status: status }), false);
  assert.match(details, /"desktop_lockdown_status",/);
  assert.match(details, /"desktop_lockdown_message",/);
  assert.match(details, /setLiveDetailHotFields\(\(prev\) => \(\{ \.\.\.prev, \.\.\.nextDetailHotFields \}\)\)/);
  assert.match(details, /<ClientDetailsInfoSection\s+client=\{liveClient\}/);
});


test("detail tab uses parent hot-read wake without new transport or background polling",()=>{
  const details=read("src/pages/clientdetailspage/ClientDetailsPage.jsx");
  const tabs=read("src/pages/clientdetailspage/ClientDetailsInfoSection.jsx");
  const runner=read("scripts/runLiveOperatorQualification.mjs");
  assert.match(details,/requestVisibleControlRoomRead\(isPageVisible\(\), hotPollWakeRef, hotPollRealtimeResyncRef\)/);
  assert.match(details,/onDetailTabRead=\{requestDetailTabRead\}/);
  const tabChange=tabs.slice(tabs.indexOf("onChange={(_event, value) => {\n            if (value === currentTab)"),tabs.indexOf("variant={isMobile ? \"scrollable\" : \"standard\"}"));
  assert.match(tabChange,/if \(value !== "calendar"\) onDetailTabRead\?\.\(\)/);
  assert.doesNotMatch(tabChange,/fetch\(|apiClient|setInterval|setTimeout/);
  assert.match(details,/if \(hotPollRealtimeResyncRef\.current\) \{\s+hotPollRealtimeResyncRef\.current = false;\s+continue;/);
  assert.match(runner,/refreshDeadline=performance\.now\(\)\+70000/);
  assert.match(runner,/refreshDeadline-performance\.now\(\)/);
  assert.match(runner,/freshProjection\(page,readKey,mark,25000\)/);
  assert.match(runner,/nextSystem&&performance\.now\(\)<=refreshDeadline/);
});



test("Chrome package status shows active lock match, drift or stale without update authority", async()=>{
  const {chromePackageView}=await import("../src/utils/controlRoomReadValues.mjs");
  const version="152.0.7977.82-1";
  const client={presence:{status:{is_online:true}},chrome_package:{schema_version:1,
    installed_version:version,active_lock_version:version,state:"matches_active_lock"}};
  assert.equal(chromePackageView(client).level,"ok");
  assert.equal(chromePackageView({...client,chrome_package:{...client.chrome_package,state:"stale"}}).level,"warn");
  assert.equal(chromePackageView({...client,presence:{status:{is_online:false}}}).level,"warn");
  const drift={...client.chrome_package,installed_version:"153.0.1.1-1",state:"differs_from_active_lock"};
  assert.equal(chromePackageView({...client,chrome_package:drift}).level,"error");
  assert.equal(chromePackageView({...client,chrome_package:{...drift,state:"matches_active_lock"}}).level,"warn");
  assert.equal(chromePackageView({}).level,"warn");
});
