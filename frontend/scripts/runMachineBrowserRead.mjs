// Actual deployed frontend in disposable sandboxed Chromium. The runner
// supplies only one-use signed proofs; the page performs its own HTTPS reads
// and renders the shared production fleet component. No injected login,
// mocked API, private key in the browser, screenshots or raw data artifacts.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {get} from "node:http";
import {sign, randomBytes, createHash} from "node:crypto";
import {mkdtemp, readFile, rm, stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import {isAbsolute, join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {performance} from "node:perf_hooks";
import {ARM_EVENT, AUTO_REFRESH_MS, MACHINE_BROWSER_PATH, MACHINE_FRONTEND_ORIGIN, MACHINE_READ_URL,
  validateReadProof, validateReadProjection, validateMachineHistory} from "../src/qualification/machineBrowserReadContract.mjs";
import {restrictedControlRows, formatDiagnosticValue} from "../src/utils/controlRoomReadValues.mjs";
import {fleetVersionStatus} from "../src/pages/adminpages/clientflowReleasePlan.mjs";

const MAX_JSON = 16384;
// The production Status agent sends a durable full status checkpoint every
// 60s when unchanged, sampled on its 15s loop. A presence-only heartbeat
// does not advance status_reported_at. Budget one sampling interval beyond
// the checkpoint, while preserving the page-owned 20s automatic timer.
const DURABLE_STATUS_CHECKPOINT_MS = 60_000;
const STATUS_REPORT_INTERVAL_MS = 15_000;
const FINALIZATION_RESERVE_MS = 30_000;

export function refreshCheckpointWaitMs(first, elapsedMs) {
  const age = Date.parse(first.sampled_at) -
    Date.parse(first.projection.control.presence.status.status_reported_at);
  assert.ok(Number.isFinite(age) && age >= 0 &&
    Number.isFinite(elapsedMs) && elapsedMs >= 0);
  return Math.max(0, Math.ceil(DURABLE_STATUS_CHECKPOINT_MS +
    STATUS_REPORT_INTERVAL_MS - age - elapsedMs - AUTO_REFRESH_MS));
}
const DOMAIN = Buffer.from("clientflow/machine-browser-read/v1\0", "ascii");
function canonical(value) {
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  if (value !== null && typeof value === "object")
    return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
  return JSON.stringify(value);
}

export function signedReadProof(verified, sequence) {
  const {scope, lease, privateKey} = verified;
  assert.ok(Number.isInteger(sequence) && sequence >= 1 && sequence <= lease.max_reads &&
    lease.max_reads === 2 && lease.expires_at > Math.floor(Date.now()/1000));
  const document = {lease, scope, operation:"read_administration", sequence};
  return validateReadProof({lease_id:lease.id, sequence,
    signature:sign(null, Buffer.concat([DOMAIN, Buffer.from(canonical(document), "ascii")]), privateKey).toString("hex")});
}

export function expectedValues(value) {
  const {control, release} = value.projection;
  const versionStatus = {standard:"Matcher standard",older:"Ældre version",newer:"Nyere end standard",unknown:"Version ukendt"};
  const rows=restrictedControlRows(control);
  return {values:Object.fromEntries(rows.map(row=>
    [row.proofKey,formatDiagnosticValue(row.value,row.fallback || "ukendt")])),
    levels:Object.fromEntries(rows.map(row=>[row.proofKey,row.level||"neutral"])),
    refreshInterval:String(control.browser_refresh_interval_sec),
    releaseValues:{"stable-version":"Standardversion: "+release.stable_version,
      "fleet-count":release.fleet_count+" "+(release.fleet_count===1?"klient":"klienter"),
      "active-updates":"Aktive opdateringer (0)","active-rollbacks":"Aktive rollbacks (0)",
      "empty-updates":"Ingen aktive opdateringer.","empty-rollbacks":"Ingen aktive rollbacks."},
    row:[release.client.name, release.client.reported_version,
      versionStatus[fleetVersionStatus(release.client,release.stable_version)],"Ingen aktiv"]};
}

export function verifyReadPair(first, second, scope) {
  validateReadProjection(first, 1);
  validateReadProjection(second, 2);
  assert.deepEqual(first.scope, scope);
  assert.deepEqual(second.scope, scope);
  assert.ok(Date.parse(second.sampled_at)-Date.parse(first.sampled_at) >= AUTO_REFRESH_MS);
  assert.ok(Date.parse(second.projection.control.presence.status.status_reported_at) >
    Date.parse(first.projection.control.presence.status.status_reported_at),"Browser status timestamp did not advance");
  assert.equal(first.projection.release.revision, second.projection.release.revision);
  assert.equal(first.projection.release.stable_version, second.projection.release.stable_version);
  assert.equal(first.projection.release.client.id, second.projection.release.client.id);
  assert.equal(first.projection.release.history_sha256,second.projection.release.history_sha256);
  assert.equal(first.projection.release.surface_sha256,second.projection.release.surface_sha256);
  assert.equal(first.projection.release.fleet_count,second.projection.release.fleet_count);
  assert.deepEqual(first.projection.release.history,second.projection.release.history);
  return true;
}

async function until(fn, timeout) {
  const end = performance.now() + timeout;
  while (performance.now() < end) {
    const value = await fn();
    if (value) return value;
    await delay(150);
  }
  throw Error("Browser observation deadline exceeded");
}

// Direct loopback HTTP: no environment proxy, redirect, or remote host.
function localTargetList(port, timeoutMs) {
  return new Promise((resolve,reject)=>{
    const req=get({hostname:"127.0.0.1",port,path:"/json/list",agent:false,
      signal:AbortSignal.timeout(timeoutMs)},res=>{
      res.on("error",reject);
      if(res.statusCode!==200){
        res.resume();
        reject(Error("Unexpected Chromium target-list HTTP status: "+res.statusCode));
        return;
      }
      const chunks=[];
      let size=0;
      res.on("data",chunk=>{
        size+=chunk.length;
        if(size>65536){res.destroy(Error("Chromium target list exceeds limit"));return;}
        chunks.push(chunk);
      });
      res.on("end",()=>{
        try{
          const targets=JSON.parse(Buffer.concat(chunks).toString("utf8"));
          assert.ok(Array.isArray(targets),"Invalid Chromium target list");
          resolve(targets);
        }catch(error){reject(error);}
      });
    });
    req.on("error",reject);
  });
}

// Retry only the disposable local startup probe, never a signed read or
// evidence assertion. Both CI and live use the same bounded discovery.
export async function waitForMachineBrowserTarget(port,isRunning,{timeoutMs=15000,requestTimeoutMs=2000}={}) {
  assert.ok(Number.isInteger(port)&&port>0&&port<65536);
  assert.ok(Number.isInteger(timeoutMs)&&timeoutMs>0&&Number.isInteger(requestTimeoutMs)&&requestTimeoutMs>0);
  const end=performance.now()+timeoutMs;
  let last="no blank page";
  while(performance.now()<end){
    assert.ok(isRunning(),"Chromium exited during target discovery");
    try{
      const targets=await localTargetList(port,Math.max(1,Math.min(requestTimeoutMs,Math.ceil(end-performance.now()))));
      const target=targets.find(v=>v?.type==="page"&&v.url==="about:blank");
      if(target){
        assert.ok(typeof target.webSocketDebuggerUrl==="string","Blank page debugger URL unavailable");
        return target;
      }
      last="no blank page";
    }catch(error){
      if(!["ABORT_ERR","ECONNREFUSED","ECONNRESET","EPIPE","ETIMEDOUT"].includes(error.code))throw error;
      last=error.code;
    }
    const remaining=end-performance.now();
    if(remaining>0)await delay(Math.min(150,remaining));
  }
  throw Error("Chromium target discovery deadline exceeded: "+last);
}

export async function connectMachineBrowser(debuggerUrl, port, onEvent) {
  const address = new URL(debuggerUrl);
  assert.ok(address.protocol === "ws:" && address.hostname === "127.0.0.1" &&
    Number(address.port) === port && address.pathname.startsWith("/devtools/page/") &&
    !address.username && !address.password && !address.search && !address.hash);
  const ws = new WebSocket(address);
  await new Promise((resolve,reject) => {
    const timer = setTimeout(() => reject(Error("Debugger connection timeout")), 5000);
    ws.addEventListener("open",()=>{clearTimeout(timer);resolve();},{once:true});
    ws.addEventListener("error",()=>{clearTimeout(timer);reject(Error("Debugger unavailable"));},{once:true});
  });
  const commands = new Map(), reads = new Map();
  let next = 0, invalid = null;
  const invalidate = reason => { if (!invalid) invalid = reason; };
  ws.addEventListener("message", event => {
    let value;
    try { value = JSON.parse(event.data); } catch { invalidate("malformed CDP message"); return; }
    if (onEvent && value.method) {
      // The isolated executable CI harness may observe generic CDP events.
      // The live runner never supplies a handler or intercepts requests.
      try { onEvent(value,send); } catch { invalidate("CDP event observer failed"); }
    }
    const p = value.params;
    if (value.method === "Network.requestWillBeSent" && p?.request?.url === MACHINE_READ_URL &&
        p.request.method === "POST") {
      if (p.redirectResponse || reads.has(p.requestId) || reads.size >= 2) invalidate("redirect, duplicate or excess read");
      else reads.set(p.requestId,{id:p.requestId,status:null,finished:false});
    } else if (p && reads.has(p.requestId)) {
      const row = reads.get(p.requestId);
      if (value.method === "Network.responseReceived") {
        const response = p.response;
        if (response.url !== MACHINE_READ_URL || response.fromDiskCache || response.fromServiceWorker ||
            response.fromPrefetchCache) invalidate("unexpected response URL or cached response");
        row.status = response.status;
      } else if (value.method === "Network.loadingFinished") row.finished = true;
      else if (value.method === "Network.loadingFailed") invalidate("loadingFailed; status="+row.status+"; canceled="+Boolean(p.canceled)+"; blocked="+Boolean(p.blockedReason)+"; cors="+Boolean(p.corsErrorStatus));
      else if (value.method === "Network.requestServedFromCache") invalidate("request served from cache");
    }
    const command = commands.get(value.id);
    if (command) {
      commands.delete(value.id);clearTimeout(command.timer);
      if (value.error) command.reject(Error("Debugger command failed"));
      else command.resolve(value.result);
    }
  });
  ws.addEventListener("close",()=> {
    for (const command of commands.values()) {
      clearTimeout(command.timer);command.reject(Error("Debugger closed"));
    }
    commands.clear();
  });
  function send(method, params={}, timeout=5000) {
    return new Promise((resolve,reject)=>{
      const id = ++next;
      const timer = setTimeout(()=>{commands.delete(id);reject(Error("Debugger timeout"));},timeout);
      commands.set(id,{resolve,reject,timer});
      try { ws.send(JSON.stringify({id,method,params})); }
      catch { clearTimeout(timer);commands.delete(id);reject(Error("Debugger send failed")); }
    });
  }
  async function evaluate(expression, timeout=5000) {
    const value = await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},timeout);
    assert.ok(!value.exceptionDetails);
    return value.result?.value;
  }
  async function response(sequence) {
    const row = await until(()=>{
      assert.ok(!invalid,"Invalid browser network observation: "+invalid);
      return [...reads.values()][sequence-1]?.finished && [...reads.values()][sequence-1];
    },sequence===2?60000:35000);
    if ([409,429].includes(row.status)) return null;
    assert.equal(row.status,200);
    const data = await send("Network.getResponseBody",{requestId:row.id});
    const buffer = Buffer.from(data.body, data.base64Encoded ? "base64" : "utf8");
    assert.ok(buffer.length > 0 && buffer.length <= MAX_JSON);
    return {value:validateReadProjection(JSON.parse(buffer.toString("utf8")),sequence),
      sha256:createHash("sha256").update(buffer).digest("hex")};
  }
  function assertCompletedReads() {
    assert.ok(!invalid && reads.size===2 &&
      [...reads.values()].every(row=>row.status===200&&row.finished),
      "Unexpected browser read inventory");
  }
  function assertPendingReads(sequence) {
    const rows=[...reads.values()];
    assert.ok(!invalid && rows.length===sequence && rows.every((row,index)=>row.finished &&
      (index===sequence-1 ? [409,429].includes(row.status) : row.status===200)),
      "Unexpected pending browser read inventory");
  }
  return {send,evaluate,response,assertCompletedReads,assertPendingReads,close:()=>ws.close()};
}

async function click(peer, selector) {
  const position = await peer.evaluate(`(()=>{const e=document.querySelector(${JSON.stringify(selector)});
    if(!e||e.disabled||!e.getClientRects().length)return null;e.scrollIntoView({block:"center"});
    const r=e.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;
    return e.contains(document.elementFromPoint(x,y))?{x,y}:null;})()`);
  assert.ok(position,"Visible browser control unavailable");
  await peer.send("Input.dispatchMouseEvent",{type:"mouseMoved",...position});
  await peer.send("Input.dispatchMouseEvent",{type:"mousePressed",...position,button:"left",buttons:1,clickCount:1});
  await peer.send("Input.dispatchMouseEvent",{type:"mouseReleased",...position,button:"left",buttons:0,clickCount:1});
}

const SURFACE = '[data-testid="machine-browser-surface"]';
const BUTTON = 'button[aria-label="Opdater ClientFlow releaseadministration"]';
const TABLE = 'table[aria-label="ClientFlow klientoversigt"] tbody';
const OWNED = `location.origin===${JSON.stringify(MACHINE_FRONTEND_ORIGIN)}&&location.pathname===${JSON.stringify(MACHINE_BROWSER_PATH)}&&!location.search&&!location.hash`;
async function rendered(peer,value) {
  const expected = expectedValues(value);
  await until(async()=>await peer.evaluate(`(()=>{if(!(${OWNED}))return false;
    const root=document.querySelector(${JSON.stringify(SURFACE)});
    return root?.dataset.phase==="observed"&&Number(root.dataset.sequence)===${value.sequence};})()`),15000);
  const actual = await peer.evaluate(`(()=>{const result={values:{},levels:{},refreshInterval:"",releaseValues:{},row:[]};
    for(const key of ${JSON.stringify(Object.keys(expected.values))}){
      const e=document.querySelector('[data-testid="machine-'+key+'"]');
      if(!e||!e.getClientRects().length)return {observationError:"Missing diagnostic field: "+key};result.values[key]=e.innerText.trim();result.levels[key]=e.dataset.level;}
    const interval=document.querySelector(\'[data-testid="machine-refresh_interval"]\');
    if(!interval||interval.tagName!=="INPUT"||interval.disabled!==true||!interval.getClientRects().length)return {observationError:"Missing visible disabled native refresh input"};
    if(interval.type!=="number"||interval.min!=="0"||interval.max!=="86400"||interval.step!=="1")return {observationError:"Native refresh input constraints differ"};
    result.refreshInterval=interval.value;
    for(const key of ${JSON.stringify(Object.keys(expected.releaseValues))}){
      const e=document.querySelector('[data-testid="release-'+key+'"]');
      if(!e||!e.getClientRects().length)return {observationError:"Missing release field: "+key};result.releaseValues[key]=e.innerText.trim();}
    const rows=document.querySelectorAll(${JSON.stringify(TABLE + " tr")});
    if(rows.length!==1||rows[0].cells.length!==4)return {observationError:"Fleet row shape differs"};
    result.row=[...rows[0].cells].map((e,i)=>i===1?e.innerText.trim().split("\\n")[0]:e.innerText.trim());
    return result;})()`);
  assert.ok(actual && !actual.observationError,actual?.observationError || "Rendered projection unavailable");
  assert.deepEqual(actual,expected,"Rendered projection differs");
}

const HISTORY = '[data-testid="machine-release-surface"]';
const FLEET_TOGGLE='[data-testid="release-fleet-toggle"]';
const HISTORY_TOGGLE='[data-testid="release-history-toggle"]';
const HISTORY_MORE='[data-testid="release-history-more"]';
const HISTORY_LESS='[data-testid="release-history-less"]';

async function expand(peer,selector) {
  assert.equal(await peer.evaluate(`document.querySelector(${JSON.stringify(selector)})?.getAttribute("aria-expanded")`),"false");
  await click(peer,selector);
  await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(selector)})?.getAttribute("aria-expanded")==="true"`),5000);
  await delay(400);
}

export function expectedHistory(value) {
  const rows=validateMachineHistory(value.projection.release,value.scope,value.sampled_at);
  return rows.map(row=>({
    key:row.key,
    labels:row.type==="update" ? ["Opdatering","ClientFlow "+row.item.target_version,
      "Gennemført","Rapporteret version: "+row.item.target_version] :
      ["Rollback",row.sourceVersion+" → "+row.targetVersion,"Gennemført",
        "Kilde: "+(row.item.installation_source==="server"?"Server":"Lokal klient"),
        "Verificeret version: "+row.targetVersion],
    detail:row.type==="update" ? "Deployment-ID: "+row.item.id : "Rollback-ID: "+row.item.operation_id,
  }));
}

async function historyRoundTrip(peer,value) {
  const expected=expectedHistory(value);
  const keys=()=>peer.evaluate(`[...document.querySelectorAll(${JSON.stringify(HISTORY+" [data-operation-key]")})].map(e=>e.dataset.operationKey)`);
  await expand(peer,HISTORY_TOGGLE);
  assert.deepEqual(await keys(),expected.slice(0,3).map(row=>row.key),"Initial history differs");
  await click(peer,HISTORY_MORE);
  await until(async()=>JSON.stringify(await keys())===JSON.stringify(expected.map(row=>row.key)),5000);
  for (const row of expected) {
    const selector=HISTORY+' [data-operation-key="'+row.key+'"]';
    const summary=selector+" details > summary";
    const text=await peer.evaluate(`document.querySelector(${JSON.stringify(selector)})?.innerText`);
    assert.ok(typeof text==="string"&&row.labels.every(label=>text.includes(label)));
    assert.equal(await peer.evaluate(`document.querySelector(${JSON.stringify(selector+" details")})?.open`),false);
    await click(peer,summary);
    await until(()=>peer.evaluate(`(()=>{const e=document.querySelector(${JSON.stringify(selector+" details")});
      return e?.open===true&&e.innerText.includes(${JSON.stringify(row.detail)});})()`),5000);
    await click(peer,summary);
    await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(selector+" details")})?.open===false`),5000);
  }
  await click(peer,HISTORY_LESS);
  await until(async()=>JSON.stringify(await keys())===JSON.stringify(expected.slice(0,3).map(row=>row.key)),5000);
}

async function filterFleet(peer,value) {
  const selector='input[type="text"]';
  const count=await peer.evaluate(`document.querySelectorAll(${JSON.stringify(selector)}).length`);
  assert.equal(count,1);
  await click(peer,selector);
  await peer.send("Input.insertText",{text:"qualification-no-match-"+randomBytes(8).toString("hex")});
  await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(TABLE)})?.innerText.includes("Ingen klienter matcher visningen.")`),5000);
  await peer.send("Input.dispatchKeyEvent",{type:"rawKeyDown",key:"a",code:"KeyA",modifiers:2,windowsVirtualKeyCode:65});
  await peer.send("Input.dispatchKeyEvent",{type:"keyUp",key:"a",code:"KeyA",modifiers:2,windowsVirtualKeyCode:65});
  await peer.send("Input.insertText",{text:value.projection.release.client.name});
  await until(()=>peer.evaluate(`(()=>{const row=document.querySelector(${JSON.stringify(TABLE+" tr")});
    return row?.cells?.length===4&&row.cells[0].innerText.trim()===${JSON.stringify(value.projection.release.client.name)};})()`),5000);
  await rendered(peer,value);
}

async function read(peer,verified,sequence) {
  assert.ok(await peer.evaluate(OWNED));
  const proof = signedReadProof(verified,sequence);
  await peer.evaluate(`window.dispatchEvent(new CustomEvent(${JSON.stringify(ARM_EVENT)},{detail:${JSON.stringify(proof)}}))`);
  if (sequence===1) {
    await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(BUTTON)})?.disabled===false`),5000);
    await click(peer,BUTTON);
  } else {
    await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(SURFACE)})?.dataset.phase==="refresh_scheduled"&&
      document.querySelector(${JSON.stringify(BUTTON)})?.disabled===true&&document.visibilityState==="visible"`),5000);
    // No click or injected network request for the refresh.
  }
  const observed = await peer.response(sequence);
  if (!observed) {
    await until(()=>peer.evaluate(`(()=>{const root=document.querySelector(${JSON.stringify(SURFACE)});
      return root?.dataset.phase==="pending"&&Number(root.dataset.sequence)===0&&
        document.querySelector(${JSON.stringify(BUTTON)})?.disabled===true&&
        !root.querySelector(\'[data-testid="machine-control-surface"]\')&&
        !root.querySelector(\'[data-testid="machine-release-surface"]\');})()`),5000);
    peer.assertPendingReads(sequence);
    return null;
  }
  assert.deepEqual(observed.value.scope,verified.scope,"Browser response scope differs");
  await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(SURFACE)})?.dataset.phase==="observed"&&
    Number(document.querySelector(${JSON.stringify(SURFACE)})?.dataset.sequence)===${sequence}`),15000);
  await expand(peer,FLEET_TOGGLE);
  await rendered(peer,observed.value);
  assert.equal(await peer.evaluate(`document.querySelector(${JSON.stringify(SURFACE)})?.dataset.readMode`),
    sequence===1?"manual":"automatic");
  return observed;
}

// The same actual browser driver is mandatory in live qualification and
// the isolated, synthetic CI executable test. No fixture mode exists in
// the live entry point.
// Fixed stage labels only. No raw CDP events, payloads, URLs, credentials or
// asserted physical state are exported; false still means NOT_OBSERVED.
export async function exerciseMachineBrowser(peer,verified,onPending=()=>{}) {
  await peer.send("Page.enable");
  await peer.send("Network.enable");
  await peer.send("Network.setCacheDisabled",{cacheDisabled:true});
  await peer.send("Network.setBypassServiceWorker",{bypass:true});
  const navigation=await peer.send("Page.navigate",{url:MACHINE_FRONTEND_ORIGIN+MACHINE_BROWSER_PATH});
  assert.ok(!navigation.errorText,"Exact browser navigation failed");
  await until(async()=>{try{return await peer.evaluate(OWNED);}catch{return false;}},15000);
  // Exact frontend identity. The live caller supplies the deployed runtime;
  // the isolated CI caller supplies the actual production-build metadata.
  const exact = await peer.evaluate(`(async()=>{const r=await fetch("/release.json",{cache:"no-store",credentials:"omit",redirect:"error"});
    if(!r.ok)return false;const v=await r.json();return v.product==="PlanIQ Display"&&v.component==="frontend"&&
    v.commit===${JSON.stringify(verified.scope.runtime_commit)};})()`,10000);
  if (!exact) { onPending("frontend_identity"); return false; }
  await until(()=>peer.evaluate(`Boolean(document.querySelector(${JSON.stringify(SURFACE)}))`),15000);
  const first = await read(peer,verified,1);
  if (!first) { onPending("initial_read"); return false; }
  const firstReceivedAt = performance.now();
  await filterFleet(peer,first.value);
  await historyRoundTrip(peer,first.value);
  // Wait before arming the second one-use proof. Do not fetch, poll, replay
  // a consumed proof, replace the browser timer or assert fresh status.
  const wait = refreshCheckpointWaitMs(first.value, performance.now()-firstReceivedAt);
  if (verified.lease.expires_at * 1000 - Date.now() <
      wait + AUTO_REFRESH_MS + FINALIZATION_RESERVE_MS) {
    onPending("lease_budget");
    return false;
  }
  if (wait > 0) await delay(wait);
  const second = await read(peer,verified,2);
  if (!second) { onPending("automatic_refresh_read"); return false; }
  verifyReadPair(first.value,second.value,verified.scope);
  await filterFleet(peer,second.value);
  await historyRoundTrip(peer,second.value);
  peer.assertCompletedReads();
  return {response_sha256:[first.sha256,second.sha256],rendered_read_pair:true,fleet_search_round_trip:true,
    automatic_refresh_verified:true,machine_history_rendered:true,
    machine_history_sha256:second.value.projection.release.history_sha256,
    release_surface_rendered:true,release_surface_sha256:second.value.projection.release.surface_sha256};
}

export async function runMachineBrowserRead({verified,chrome,onPending=()=>{}}) {
  assert.ok(typeof chrome === "string" && isAbsolute(chrome) && (await stat(chrome)).isFile());
  // Avoid starting with a lease that cannot cover a fresh browser session.
  if (verified.lease.expires_at - Math.floor(Date.now()/1000) < 120) {
    onPending("lease_budget");
    return false;
  }
  const profile = await mkdtemp(join(tmpdir(),"planiq-machine-browser-"));
  let child,peer;
  try {
    const env = Object.fromEntries(["PATH","HOME","LANG","LC_ALL","TMPDIR"].filter(k=>process.env[k]).map(k=>[k,process.env[k]]));
    child = spawn(chrome,["--headless=new","--no-first-run","--no-default-browser-check",
      "--disable-background-networking","--remote-debugging-address=127.0.0.1","--remote-debugging-port=0",
      "--window-size=1280,900","--user-data-dir="+profile,"about:blank"],{env,stdio:"ignore"});
    let failed = false;
    child.on("error",()=>{failed=true;});
    const port = await until(async()=>{
      assert.ok(!failed && child.exitCode===null,"Chromium unavailable");
      try {
        const p=Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0]);
        return Number.isInteger(p)&&p>0&&p<65536?p:false;
      } catch { return false; }
    },20000);
    const target = await waitForMachineBrowserTarget(port,()=>!failed&&child.exitCode===null);
    peer = await connectMachineBrowser(target.webSocketDebuggerUrl,port);
    return await exerciseMachineBrowser(peer,verified,onPending);
  } finally {
    peer?.close();
    if (child && child.exitCode===null) {
      child.kill("SIGTERM");
      for(let i=0;i<20&&child.exitCode===null;i++) await delay(100);
      if(child.exitCode===null) child.kill("SIGKILL");
    }
    await rm(profile,{recursive:true,force:true,maxRetries:3,retryDelay:100});
  }
}
