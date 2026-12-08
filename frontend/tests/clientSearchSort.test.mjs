import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  clientMatchesSearch,
  organizationNamesById,
  sortLivestreamClients,
} from "../src/utils/clientSearchSort.mjs";

const organizations = organizationNamesById([
  { id: 10, name: "Aarhus Kultur" },
  { id: 20, name: "Østervang" },
]);
const clients = [
  { id: 56, name: "Viborg2", hostname: "nuc-v2", locality: "Grønnegade", organization_id: 20,
    wifi_ip_address: "192.168.126.170", presence: { is_online: true }, sort_order: 3 },
  { id: 42, name: "Randers1", locality: "Torvet", organization_id: 10,
    presence: { is_online: false }, sort_order: 1 },
  { id: 48, name: "Randers2", locality: "Banegården", organization_id: 10,
    presence: { is_online: true }, sort_order: 2 },
];

test("client search matches organization, identity, locality and network without modifying source", () => {
  for (const text of ["østervang", "ØSTERVANG", "viborg", "56", "Grønnegade", "192.168.126"]) {
    assert.deepEqual(clients.filter((c) => clientMatchesSearch(c, text, organizations)).map((c) => c.id), [56]);
  }
  assert.deepEqual(clients.filter((c) => clientMatchesSearch(c, "AARHUS", organizations)).map((c) => c.id), [42, 48]);
  assert.deepEqual(clients.filter((c) => clientMatchesSearch(c, "", organizations)).map((c) => c.id), [56, 42, 48]);
  assert.deepEqual(clients.filter((c) => clientMatchesSearch(c, "bogus", organizations)), []);
  assert.equal(clients.length, 3);
});

test("unavailable organizations are not incorrectly exposed via search", () => {
  assert.equal(clientMatchesSearch(clients[0], "østervang", new Map()), false);
  assert.equal(clientMatchesSearch(clients[0], "20", new Map()), false);
  assert.equal(clientMatchesSearch(clients[0], "nuc-v2", organizations), false, "hostname is not in the authorized list API");
});

test("livestream sort is immutable, stable and reflects requested order", () => {
  const before = JSON.stringify(clients);
  assert.deepEqual(sortLivestreamClients(clients, "online").map((c) => c.id), [48, 56, 42]);
  assert.deepEqual(sortLivestreamClients(clients, "name").map((c) => c.id), [42, 48, 56]);
  assert.deepEqual(sortLivestreamClients(clients, "name_desc").map((c) => c.id), [56, 48, 42]);
  assert.deepEqual(sortLivestreamClients(clients, "manual").map((c) => c.id), [42, 48, 56]);
  assert.deepEqual(sortLivestreamClients(clients, "location").map((c) => c.id), [48, 56, 42]);
  assert.deepEqual(sortLivestreamClients(clients, "organization", organizations).map((c) => c.id), [56, 42, 48]);
  assert.equal(JSON.stringify(clients), before);
});

test("frontend filtering never writes manual drag-order to backend", () => {
  const list = readFileSync(new URL("../src/pages/ClientInfoPage.jsx", import.meta.url), "utf8");
  assert.match(list, /visibleApprovedClients\.map\(/);
  assert.match(list, /isDragDisabled=\{[\s\S]*?searchActive/);
  assert.match(list, /if \(!canManageClients \|\| searchActive\)/);
  assert.match(list, /clientMatchesSearch\(c, clientSearch, organizationNameMap\)/);
  const live = readFileSync(new URL("../src/pages/adminpages/LivestreamOverview.jsx", import.meta.url), "utf8");
  assert.match(live, /getOrganizations\(\)\.then/);
  assert.match(live, /sortLivestreamClients/);
  assert.match(live, /clientMatchesSearch/);
  assert.match(live, /<LivestreamTile key=\{client\.id\}/);
  assert.doesNotMatch(live, /getOrganizations\(\)[\s\S]{0,200}setInterval/);
});


test("online ordering keeps confirmed offline separate from unknown", async () => {
  const { clientPresenceState, sortLivestreamClients: sort } = await import("../src/utils/clientSearchSort.mjs");
  const online = { id: 1, name: "Z", presence: { is_online: true } };
  const offline = { id: 2, name: "Y", presence: { is_online: false } };
  const unknown = { id: 3, name: "A", presence: { is_online: null } };
  assert.equal(clientPresenceState(online), "online");
  assert.equal(clientPresenceState(offline), "offline");
  assert.equal(clientPresenceState(unknown), "unknown");
  assert.equal(clientPresenceState({}), "unknown");
  assert.deepEqual(sort([unknown, offline, online]).map((client) => client.id), [1, 2, 3]);
});


test("home status trusts fresh canonical same-boot evidence and separates stopped from failure", async ()=>{
  const {homeClientStatus}=await import("../src/utils/clientSearchSort.mjs");
  const now=Date.parse("2026-12-08T09:00:00Z");
  const domain={is_online:true,reason:"fresh_online_status",reported_at:"2026-12-08T08:59:30",
    expires_at:"2026-12-08T09:01:00",boot_id:"same",agent_version:"1.4.10"};
  const client={presence:{is_online:true,status:domain,display:domain,system:domain},
    chrome_running:true,browser_requested:true,browser_fullscreen:"fullscreen",pending_chrome_action:"none"};
  const live=homeClientStatus(client,now);
  assert.equal(live.presence.tone,"success");
  assert.equal(live.kiosk.tone,"success");
  assert.equal(live.system.tone,"success");
  assert.equal(live.version,"1.4.10");
  assert.equal(live.reportedAt,Date.parse("2026-12-08T08:59:30Z"));
  assert.equal(homeClientStatus(client,now+60000).presence.tone,"neutral");
  assert.equal(homeClientStatus(client,now+60000).kiosk.tone,"neutral");
  assert.equal(homeClientStatus({...client,browser_fullscreen:"windowed"},now).kiosk.tone,"warning");
  assert.equal(homeClientStatus({...client,chrome_running:false,browser_requested:false},now).kiosk.label,"Kiosk stoppet");
  assert.equal(homeClientStatus({...client,chrome_running:false},now).kiosk.tone,"error");
  assert.equal(homeClientStatus({...client,pending_chrome_action:"restart"},now).kiosk.tone,"warning");
  assert.equal(homeClientStatus({...client,pending_reboot:true},now).system.tone,"warning");
  assert.equal(homeClientStatus({...client,presence:{...client.presence,display:{...domain,boot_id:"different"}}},now).kiosk.tone,"neutral");
  assert.equal(homeClientStatus({...client,presence:{...client.presence,is_online:false,status:{...domain,is_online:false,reason:"status_stale"}}},now).presence.label,"Offline");
  assert.equal(homeClientStatus({presence:{is_online:false,status:{is_online:false,reason:"missing_status"}}},now).presence.tone,"neutral");
  assert.equal(homeClientStatus({...client,presence:{...client.presence,status:{...domain,reported_at:"2026-12-08T09:00:05"}}},now).presence.tone,"neutral");
});

test("home uses one scoped bulk snapshot and clears it on hidden or logout",()=>{
  const home=readFileSync(new URL("../src/HomePage.jsx",import.meta.url),"utf8");
  assert.equal((home.match(/getControlRoomClients\(/g)||[]).length,1);
  assert.match(home,/if \(!active\(\) \|\| request\) return/);
  assert.match(home,/AbortSignal.any\(\[session, controller.signal, AbortSignal.timeout\(10000\)\]\)/);
  assert.match(home,/session.addEventListener\("abort", stop/);
  assert.match(home,/document.addEventListener\("visibilitychange", resume\)/);
  assert.match(home,/HOME_FLEET_MAX_AGE_MS/);
  assert.match(home,/rows.slice\(safePage\*pageSize/);
  assert.doesNotMatch(home,/getClientById\(/);
});
