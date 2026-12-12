import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { isPlayableHlsHealth } from "../src/utils/livestreamHealth.mjs";
import { createLivestreamViewerLease, createDesktopLivestreamSession, rememberLivestreamFrame, rememberDesktopLivestreamPresentation }
  from "../src/pages/clientdetailspage/livestreamBrowserTiming.mjs";

function read(relativePath) {
  return readFileSync(new URL(`../${relativePath}`, import.meta.url), "utf8");
}

const source = readFileSync(
  new URL("../src/pages/clientdetailspage/ClientDetailsLivestreamSection.jsx", import.meta.url),
  "utf8",
);

test("ordinary viewer lifecycle delegates lease ownership to Livestream v2", () => {
  assert.doesNotMatch(source, /clearAll:\s*true/);
  assert.doesNotMatch(source, /clear_all:/);
  assert.match(source, /Viewer-presence ejer Livestream-v2 lifecycle server-side/);
  assert.match(source, /\/api\/livestream-v2\/hls\/\$\{encodeURIComponent\(clientId\)\}\/viewer-heartbeat/);
});

test("browser stale watchdog reloads playback without commanding producer restart", () => {
  const staleEffect = source.slice(
    source.indexOf("// Stale watchdog"),
    source.indexOf("// Playback watchdog"),
  );
  assert.match(staleEffect, /setLocalRefreshKey/);
  assert.doesNotMatch(staleEffect, /ensureStreamStarted/);
  assert.doesNotMatch(staleEffect, /livestream_start/);
});

test("HLS.js uses bounded load policies and no deprecated retry knobs", () => {
  for (const token of ["manifestLoadPolicy", "playlistLoadPolicy", "fragLoadPolicy"]) {
    assert.match(source, new RegExp(token));
  }
  for (const deprecated of [
    "manifestLoadingTimeOut",
    "manifestLoadingMaxRetry",
    "fragLoadingTimeOut",
    "fragLoadingMaxRetry",
    "liveBackBufferLength",
  ]) {
    assert.doesNotMatch(source, new RegExp(deprecated));
  }
  assert.doesNotMatch(source, /maxNumRetry:\s*999/);
});


test("control-room navigation does not explicitly stop backend-owned viewer lifecycle", () => {
  const page = read("src/pages/clientdetailspage/ClientDetailsPage.jsx");
  const section = read("src/pages/clientdetailspage/ClientDetailsLivestreamSection.jsx");
  assert.doesNotMatch(page, /clientAction\(client\.id,\s*["']livestream_stop["'],\s*["']control_room_back["']/);
  assert.match(page, /Navigation er ikke en eksplicit stophandling/);
  assert.match(section, /Viewer-presence ejer Livestream-v2 lifecycle server-side/);
  assert.match(section, /sendViewerLeave/);
  assert.match(section, /viewer-leave/);
  const terminal = read("src/pages/clientdetailspage/terminal/ClientTerminalDialog.jsx");
  assert.doesNotMatch(terminal, /Stop livestream lokalt/);
  assert.doesNotMatch(terminal, /LIVESTREAM_LOCAL_SAFE_STOP_COMMAND/);
});


test("livestream UI uses the dedicated v2 control plane", () => {
  const api = read("src/api/api.js");
  assert.match(source, /\/api\/livestream-v2\/clients\/\$\{encodeURIComponent\(clientId\)\}\/command/);
  assert.doesNotMatch(source, /Start livestream/);
  assert.doesNotMatch(source, /Stop livestream/);
  assert.doesNotMatch(source, /handleExplicitStart/);
  assert.doesNotMatch(source, /handleExplicitStop/);
  assert.match(source, /if \(!resp\.ok\)/);
  assert.match(source, /Viewer-heartbeat fejlede/);
  assert.match(api, /mappedAction\.startsWith\("livestream_"\)/);
  assert.match(api, /\? "livestream-command"/);
  assert.doesNotMatch(api, /\/api\/livestream\/(?:status|start|stop)\//);
});

test("display changes refresh only the browser while backend owns the generation", () => {
  assert.doesNotMatch(source, /resetHlsFiles/);
  const start = source.indexOf("const refreshPlayerAfterDisplayChange");
  const end = source.indexOf("\n  useEffect(() => {", start);
  const callback = source.slice(start, end);
  assert.match(callback, /streamHasBeenActive/);
  assert.match(callback, /resetStreamState\(\)/);
  assert.match(callback, /setLocalRefreshKey/);
  assert.doesNotMatch(callback, /sendLivestreamCommand|ensureStreamStarted|livestream_restart/);
  assert.match(source, /lastObservedGenerationRef.current !== observedGeneration/);
  const wall = read("src/pages/adminpages/LivestreamOverview.jsx");
  assert.match(wall, /observedGeneration !== nextObservedGeneration/);
});

test("livestream stop reason remains authoritative after refresh", () => {
  const page = read("src/pages/clientdetailspage/ClientDetailsPage.jsx");
  const api = read("src/api/api.js");
  assert.match(api, /json\.livestream_stop_reason !== undefined/);
});


test("backend restart recovery keeps health observation alive and recreates HLS after network failure", () => {
  const healthBlock = source.slice(
    source.indexOf("// Poll /health"),
    source.indexOf("// HLS.js lifecycle"),
  );
  const hlsBlock = source.slice(
    source.indexOf("// HLS.js lifecycle"),
    source.indexOf("// Stale watchdog"),
  );
  assert.doesNotMatch(healthBlock, /setServerReady\(true\);[\s\S]{0,200}return;/);
  assert.match(healthBlock, /setServerReady\(false\)/);
  assert.match(hlsBlock, /Hls\.ErrorTypes\.NETWORK_ERROR/);
  assert.match(hlsBlock, /setLocalRefreshKey/);
});

test("livestream surfaces viewer contact immediately and keeps the in-video overlay as the single status authority", () => {
  assert.match(source, /setViewerContactEstablished\(true\)/);
  assert.match(source, /Kontakt til Livestream etableret/);
  assert.match(source, /severity:\s*"info",\s*title: "Kontakt til Livestream etableret"/);
  assert.match(source, /presentedVideo\?\.progressed !== true/);
  assert.match(source, /rgba\(6,78,59,0\.72\)/);
  assert.doesNotMatch(source, /\? "Stream offline"[\s\S]*\? "Stream live"[\s\S]*"Afventer stream"/);
});


test("steady-state Livestream media uses short-lived capability and event-driven segment observation", () => {
  assert.equal((source.match(/last-segment-info/g) || []).length, 0);
  assert.match(source, /\/api\/hls-cap\/\$\{clientId\}\/health/);
  assert.match(source, /payload\?\.media_capability/);
  assert.match(source, /Hls\.Events\.FRAG_CHANGED/);
  assert.match(source, /HEALTH_STABLE_POLL_MS = 10_000/);
  assert.match(source, /VIEWER_HEARTBEAT_MS = 25_000/);
  assert.match(source, /visibilitychange/);
  assert.match(source, /!pageVisible \|\| !hasMediaCapability/);
});

test("hidden Livestream inactivity timer is lifecycle-independent and recoverable", () => {
  assert.match(source, /const hiddenInactivityTimerRef = useRef\(null\)/);
  const visibilityStart = source.indexOf("// Page Visibility is the media-work authority");
  const visibilityEnd = source.indexOf("// Viewer-presence ejer Livestream-v2 lifecycle server-side", visibilityStart);
  assert.ok(visibilityStart >= 0 && visibilityEnd > visibilityStart);
  const visibilityBlock = source.slice(visibilityStart, visibilityEnd);
  assert.match(visibilityBlock, /HIDDEN_INACTIVITY_STOP_MS/);
  assert.match(visibilityBlock, /setInactivityStopped\(true\)/);
  assert.match(visibilityBlock, /setInactivityStopped\(false\)/);
  assert.match(visibilityBlock, /document\.addEventListener\("visibilitychange", applyVisibility\)/);
  assert.match(visibilityBlock, /document\.removeEventListener\("visibilitychange", applyVisibility\)/);
});


test("livestream control and viewer heartbeat use refresh-aware auth and hide raw timeout errors", () => {
  const api = read("src/api/api.js");
  assert.match(source, /authenticatedFetch\(\s*`\$\{apiUrl\}\/api\/livestream-v2\/clients/);
  assert.match(source, /authenticatedFetch\(`\$\{apiUrl\}\/api\/livestream-v2\/hls/);
  assert.match(source, /isRequestTimeout\(err\)/);
  assert.match(source, /Livestream-kontakt er forsinket — prøver igen automatisk/);
  assert.match(api, /export function authenticatedFetch/);
});

test("livestream overview exposes playback latency and fullscreen per tile", () => {
  const overview = read("src/pages/adminpages/LivestreamOverview.jsx");
  assert.match(overview, /FullscreenIcon/);
  assert.match(overview, /toggleLivestreamFullscreen\(previewRef\.current,\s*videoRef\.current\)/);
  assert.match(overview, /<LivestreamFullscreenViewport\b/);
  const fullscreen = read("src/pages/clientdetailspage/livestreamViewport.mjs");
  assert.match(fullscreen, /container\.requestFullscreen\(\)/);
  assert.match(overview, /aria-label=\{`Vis \$\{client\.name/);
  assert.match(overview, /livestreamLatencyStatus\(visibleState === "live" && shouldRun && currentFrames \? latencySeconds : null\)/);
  assert.match(overview, /label=\{statusLabel\}/);
  assert.match(overview, /frameObservation\?\.progressed === true/);
  assert.doesNotMatch(overview, /formatLatency\(/);
  assert.match(overview, /hlsRef\.current\?\.latency/);
  assert.match(overview, /seekable\.end/);
  assert.match(overview, /authenticatedFetch\(`\$\{apiUrl\}\/api\/livestream-v2\/hls/);
});


test("wall reports decoded video dimensions and native HLS starts only on actual playback", () => {
  const wall = read("src/pages/adminpages/LivestreamOverview.jsx");
  assert.match(wall, /video\?\.videoWidth/);
  assert.match(wall, /video\?\.videoHeight/);
  assert.match(wall, /onResize=\{updateVideoResolution\}/);
  assert.match(wall, /onEmptied=\{\(\) => setVideoResolution\(null\)\}/);
  assert.match(wall, /if \(cancelled \|\| reportedPlayable \|\| video\.paused \|\| video\.readyState < 2\) return/);
  const native = wall.split('if (video.canPlayType("application/vnd.apple.mpegurl"))', 2)[1].split('setState("error")', 1)[0];
  assert.doesNotMatch(native, /setState\("live"\)/);
  assert.match(wall, /if \(nativeHls\) \{[\s\S]*?setState\("live"\)/);
  assert.match(wall, /Number\.isSafeInteger\(viewers\) && viewers >= 0 \? viewers : null/);
});

test("wall caps mounted tiles and suspends media on unverified inventory", () => {
  const wall = read("src/pages/adminpages/LivestreamOverview.jsx");
  assert.match(wall, /const PAGE_SIZE = 12/);
  assert.match(wall, /sortedClients\.slice\(safePage \* PAGE_SIZE, \(safePage \+ 1\) \* PAGE_SIZE\)/);
  assert.match(wall, /visibleClients\.map/);
  assert.match(wall, /pageMediaActive=\{pageMediaActive && inventoryValid\}/);
  assert.match(wall, /if \(!inventoryActive\.current \|\| inventoryRequest\.current\) return/);
});


test("HLS startup has bounded browser-only recovery after verified backend readiness", () => {
  const block = source.slice(source.indexOf("// Before the manifest is ready"), source.indexOf("// Stale watchdog"));
  assert.match(source, /HLS_STARTUP_RECOVERY_MS = 30_000/);
  assert.match(block, /!serverReady \|\| manifestReady/);
  assert.match(block, /!pageVisible \|\| !hasMediaCapability/);
  assert.match(block, /needsTapToPlay \|\| \(pilotGeneration && !isTouchHandset\)/);
  assert.match(block, /setLocalRefreshKey/);
  assert.match(block, /clearTimeout\(timer\)/);
  assert.doesNotMatch(block, /ensureStreamStarted|sendLivestreamCommand|livestream_restart/);
  const health = source.slice(source.indexOf("// Poll /health"), source.indexOf("// HLS.js lifecycle"));
  assert.match(health, /else if \(!stop\) \{\s*\/\/ HTTP errors[\s\S]*?observedReady = false;\s*setServerReady\(false\)/);
});

test("both livestream views require explicit fresh segment evidence", () => {
  assert.equal(isPlayableHlsHealth({has_segments:true,is_stale:false}), true);
  for (const health of [null, {}, {has_segments:true}, {has_segments:true,is_stale:true},
    {has_segments:"true",is_stale:false}, {has_segments:true,is_stale:0}]) {
    assert.equal(isPlayableHlsHealth(health), false);
  }
  assert.match(source, /isPlayableHlsHealth\(data\)/);
  assert.match(read("src/pages/adminpages/LivestreamOverview.jsx"), /isPlayableHlsHealth\(health\)/);
});

function leaseFixture() {
  let next = 0;
  const leaves = [], results = [], errors = [];
  const lease = createLivestreamViewerLease({makeId: () => "lease-"+(++next),
    lateSource:"late", leave: (id,source) => leaves.push([id,source])});
  return {lease, leaves, results, errors,
    heartbeat: request => lease.heartbeat(request, p=>results.push(p), e=>errors.push(e))};
}

test("short tab switches keep one identity and coalesce concurrent heartbeats", async () => {
  const f=leaseFixture();
  const id=f.lease.activate();
  let resolve;
  const first=f.heartbeat(viewer_id=>new Promise(r=>{resolve=()=>r({viewer_id});}));
  assert.equal(f.lease.activate(),id);
  assert.equal(await f.heartbeat(()=>{throw Error("duplicate request");}),false);
  resolve();
  assert.equal(await first,true);
  assert.deepEqual(f.results,[{viewer_id:id}]);
  assert.deepEqual(f.leaves,[]);
});

test("late heartbeat and late leave are confined to retired viewer identity", async () => {
  const f=leaseFixture();
  const old=f.lease.activate();
  let resolve;
  const pending=f.heartbeat(viewer_id=>new Promise(r=>{resolve=()=>r({viewer_id});}));
  f.lease.retire("hidden");
  f.lease.retire("duplicate");
  const fresh=f.lease.activate();
  assert.notEqual(fresh,old);
  assert.equal(await f.heartbeat(async viewer_id=>({viewer_id})),true);
  resolve();
  assert.equal(await pending,false);
  assert.deepEqual(f.results,[{viewer_id:fresh}]);
  assert.deepEqual(f.leaves,[[old,"hidden"],[old,"late"]]);
  assert.deepEqual(f.errors,[]);
});

test("late network error cannot replace current viewer state", async () => {
  const f=leaseFixture(), old=f.lease.activate();
  let reject;
  const pending=f.heartbeat(()=>new Promise((_r,j)=>{reject=j;}));
  f.lease.retire("unmount");
  const fresh=f.lease.activate();
  reject(Error("late timeout"));
  assert.equal(await pending,false);
  assert.deepEqual(f.errors,[]);
  assert.deepEqual(f.leaves,[[old,"unmount"],[old,"late"]]);
  assert.equal(await f.heartbeat(async viewer_id=>({viewer_id})),true);
  assert.deepEqual(f.results,[{viewer_id:fresh}]);
});

test("wrong heartbeat identity fails closed and current lease remains retryable", async () => {
  const f=leaseFixture(), id=f.lease.activate();
  assert.equal(await f.heartbeat(async ()=>({viewer_id:"wrong"})),false);
  assert.equal(f.errors.length,1);
  assert.deepEqual(f.results,[]);
  assert.equal(await f.heartbeat(async viewer_id=>({viewer_id})),true);
  assert.deepEqual(f.results,[{viewer_id:id}]);
  f.lease.retire("unmount");
  assert.equal(await f.heartbeat(()=>{throw Error("retired request");}),false);
});

test("both real viewer components use the same fenced lease without changing warm grace", () => {
  const wall=read("src/pages/adminpages/LivestreamOverview.jsx");
  for (const component of [wall,source]) {
    assert.match(component,/createLivestreamViewerLease\(/);
    assert.match(component,/lease\.heartbeat\(/);
    assert.match(component,/lease\.activate\(\)/);
    assert.match(component,/lease\.retire\(/);
  }
  assert.match(source,/HIDDEN_MEDIA_WARM_GRACE_MS = 30_000/);
  assert.match(wall,/PAGE_HIDDEN_WARM_GRACE_MS = 30_000/);
  assert.match(source,/window\.addEventListener\("pageshow", onFocus\)/);
});


test("desktop viewing period preserves the 29/30 and 179/180 second boundaries",()=>{
  let now=0,id=0;
  const q=createDesktopLivestreamSession({now:()=>now,makeId:()=>String(++id).padStart(32,"0")});
  assert.equal(q.sync(true,true).nextAt,180000);
  const first=q.viewerId();
  const root=first.split("-").at(-2);
  assert.equal(first.split("-").at(-1),root);
  now=1000;assert.equal(q.sync(false,true).active,true);
  now=30000;assert.equal(q.sync(false,true).active,true);
  assert.equal(q.sync(true,true).retire,null);
  now=40000;assert.equal(q.sync(false,true).nextAt,70000);
  now=69000;assert.equal(q.sync(false,true).active,true);
  now=69999;assert.equal(q.sync(false,true).active,true);
  now=70000;assert.deepEqual(q.sync(false,true),{active:false,expired:false,revision:1,
    retire:"desktop_hidden_timeout",nextAt:180000});
  now=71000;assert.equal(q.sync(true,true).active,true);
  const second=q.viewerId();
  assert.equal(second.split("-").at(-2),root);
  assert.notEqual(first,second);
  now=179000;assert.equal(q.sync(true,true).active,true);
  now=179999;assert.equal(q.canView(),true);
  now=180000;assert.equal(q.canView(),false);
  assert.equal(q.sync(true,true).retire,"desktop_absolute_timeout");
  assert.equal(q.sync(true,true).expired,true);
  now=250000;assert.equal(q.sync(true,true).active,false);
  assert.equal(q.restart(false,true),false);
  assert.equal(q.restart(true,true),true);
  assert.equal(q.sync(true,true).nextAt,430000);
  assert.notEqual(q.viewerId().split("-").at(-2),root);
});

test("desktop return after throttled hidden timer retires old lease before reactivation",()=>{
  let now=0;
  const q=createDesktopLivestreamSession({now:()=>now,makeId:()=>"a".repeat(32)});
  const first=q.sync(true,true);
  now=1000;q.sync(false,true);
  now=31000;
  const returned=q.sync(true,true);
  assert.equal(returned.retire,"desktop_hidden_timeout");
  assert.equal(returned.active,true);
  assert.equal(q.canView(first.revision),false);
  assert.equal(q.canView(returned.revision),true);
  now=181000;assert.equal(q.sync(true,true).expired,true);
});

test("late heartbeat response cannot rewind a newer visibility transition",async()=>{
  const f=leaseFixture();
  const id=f.lease.activate();
  let resolve;
  const old=f.heartbeat(()=>new Promise(r=>{resolve=()=>r({viewer_id:id,old:true});}));
  assert.equal(await f.lease.heartbeat(async()=>({viewer_id:id,new:true}),
    p=>f.results.push(p),e=>f.errors.push(e),{replace:true}),true);
  resolve();assert.equal(await old,false);
  assert.deepEqual(f.results,[{viewer_id:id,new:true}]);
  assert.deepEqual(f.leaves,[]);
});

test("last decoded frame remains in one bounded local canvas, without serialization",()=>{
  const draws=[];
  const canvas={getContext:()=>({drawImage:(...a)=>draws.push(a)})};
  const video={readyState:2,videoWidth:2560,videoHeight:1080};
  const doc={createElement:name=>{assert.equal(name,"canvas");return canvas;}};
  assert.equal(rememberLivestreamFrame(video,null,doc),canvas);
  assert.equal(canvas.width,1920);assert.equal(canvas.height,810);
  assert.deepEqual(draws,[[video,0,0,1920,810]]);
  video.readyState=0;
  assert.equal(rememberLivestreamFrame(video,canvas,doc),canvas);
  const overlay=read("src/pages/clientdetailspage/DesktopLivestreamRestartOverlay.jsx");
  assert.match(overlay,/rgba\(15,23,42,0\.82\)/);
  assert.match(overlay,/Start livestream/);
  assert.doesNotMatch(overlay,/countdown|remainingSeconds|toDataURL|localStorage|fetch\(/);
});


test("frozen desktop presentation keeps native aspect through media teardown",()=>{
  const doc={createElement:()=>({getContext:()=>({drawImage(){}})})};
  const video={readyState:2,videoWidth:2561,videoHeight:1080};
  const presentation=rememberDesktopLivestreamPresentation(video,null,doc);
  assert.equal(presentation.aspectRatio,"2561 / 1080");
  assert.equal(presentation.frame.width,1920);
  assert.equal(presentation.frame.height,810);
  video.readyState=0;
  assert.equal(rememberDesktopLivestreamPresentation(video,presentation,doc),presentation);
  const broken={createElement:()=>({getContext:()=>null})};
  video.readyState=2;
  assert.equal(rememberDesktopLivestreamPresentation(video,presentation,broken),presentation);
  video.videoWidth=1080;video.videoHeight=1920;
  const next=rememberDesktopLivestreamPresentation(video,presentation,doc);
  assert.equal(next.aspectRatio,"1080 / 1920");
  assert.notEqual(next.frame,presentation.frame);
  assert.match(source,/frozenDesktopPresentation\?\.aspectRatio \|\| getLivestreamAspectRatio\(client\)/);
});

test("absolute deadline takes precedence while hidden, even before hidden cutoff",()=>{
  let now=0,id=0;
  const q=createDesktopLivestreamSession({now:()=>now,makeId:()=>String(++id).padStart(32,"0")});
  q.sync(true,true);
  now=170000;q.sync(false,true);
  now=179999;assert.equal(q.sync(false,true).active,true);
  now=180000;assert.equal(q.sync(false,true).retire,"desktop_absolute_timeout");
  assert.equal(q.sync(true,true).expired,true);
  assert.equal(q.restart(true,true),true);
  assert.equal(q.sync(true,true).nextAt,360000);
});
