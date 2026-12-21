// Real, headed Chromium, ordinary interactive login, no mock API or injected
// session. Never read credentials or cookies. Only exact completed display
// GETs, content-free checkpoints and historical order locator fields are read.
// The latter are restored only in this disposable profile. Display values
// stay in memory and never enter a signed report or log.
// No update, rollback, configuration or power order.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {mkdtemp,readFile,rm} from "node:fs/promises";
import {randomBytes,sign,createHash} from "node:crypto";
import {loadSigner,requireDedicatedAccount,publicKeyHex} from "./liveOperatorSigningKey.mjs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {performance} from "node:perf_hooks";
import {parseLiveArguments,createLiveNetworkObservation,advancingVideo,sameRdp,liveReport,validateCheckpoint,sameCheckpoint,hiddenDuration,expiryWindow,createReleaseWriteGuard,requireViewerHeartbeat,requireViewerRetirement,liveOperatorEvidenceUrl,requireTrustedHistoryAdmission,checkpointResponsePending,requireLiveOperatorDeployment,liveOperatorChromeEnvironment,verifyLiveOperatorPreflight,observeShortTabSwitch,waitForOrdinaryLogin,reportedRdpGeometry,createRdpReadiness,rdpComparison,checkpointAttemptOutcome,observeExpiryAndSystem} from "./liveOperatorQualificationContract.mjs";

import {controlProjection,newerControl,diagnosticsProjection,releaseProjection,sameRelease,
  assertAdministrativeObservations} from "./liveOperatorAdministrativeEvidence.mjs";

const args=parseLiveArguments(process.argv.slice(2));
import {pendingOrderLocator,receiptStorageKey} from "../src/pages/adminpages/clientflowStandardOrders.mjs";
import {selectedLocator,selectedReceiptKey} from "../src/pages/adminpages/clientflowSelectedRollback.mjs";

const observations={},administrativeObservations={};
const orderReceipts={update:null,server:null,local:null};
const signerPath=process.env.CLIENTFLOW_OPERATOR_BROWSER_SIGNING_KEY_FILE;
const challenge=signerPath?randomBytes(32).toString("hex"):null;
const envelopes=new Map();
let signer=null;

function canonical(value) {
  if(Array.isArray(value))return "["+value.map(canonical).join(",")+"]";
  if(value!==null&&typeof value==="object")
    return "{"+Object.keys(value).sort().map(key=>JSON.stringify(key)+":"+canonical(value[key])).join(",")+"}";
  return JSON.stringify(value);
}
let stage="startup",browser=null,profile=null,debugPort=null;
const peers=new Set();

async function until(fn,ms) {
  const end=performance.now()+ms;
  while(performance.now()<end) {
    const result=await fn();
    if(result)return result;
    await delay(200);
  }
  throw Error("Observation deadline exceeded");
}
async function loopback(path) {
  const response=await fetch("http://127.0.0.1:"+debugPort+path,{signal:AbortSignal.timeout(2000)});
  assert.ok(response.ok,"Local debugger unavailable");
  return response.json();
}
async function connect(url) {
  const target=new URL(url);
  assert.ok(target.protocol==="ws:" && target.hostname==="127.0.0.1" &&
    Number(target.port)===debugPort && !target.username && !target.password,
    "Unexpected debugger address");
  const ws=new WebSocket(url);
  peers.add(ws);
  await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(Error("Debugger open timeout")),5000);
    ws.addEventListener("open",()=>{clearTimeout(timer);resolve();},{once:true});
    ws.addEventListener("error",()=>{clearTimeout(timer);reject(Error("Debugger failed"));},{once:true});
  });
  let sequence=0;
  const pending=new Map(),network=createLiveNetworkObservation(args),guard=createReleaseWriteGuard(args);
  ws.addEventListener("message",event=>{
    let message;
    try{message=JSON.parse(event.data);}catch{return;}
    if(message.method?.startsWith("Network."))network.observe(message.method,message.params);
    if(message.method==="Fetch.requestPaused"){
      const {requestId,request}=message.params;
      const allowed=guard.decide(request.url,request.method);
      // A paused denied request is never continued. On a debugger failure,
      // mark the observation unusable; do not retry an uncertain write.
      void send(allowed?"Fetch.continueRequest":"Fetch.failRequest",
        allowed?{requestId}:{requestId,errorReason:"BlockedByClient"}).catch(()=>guard.failed());
    }
    const waiting=pending.get(message.id);
    if(waiting) {
      pending.delete(message.id);
      clearTimeout(waiting.timer);
      if(message.error)waiting.reject(Error("Debugger command denied"));
      else waiting.resolve(message.result);
    }
  });
  ws.addEventListener("close",()=>{
    for(const waiting of pending.values()){
      clearTimeout(waiting.timer);waiting.reject(Error("Debugger closed"));
    }
    pending.clear();
  });
  function send(method,params={},timeout=5000) {
    return new Promise((resolve,reject)=>{
      const id=++sequence;
      const timer=setTimeout(()=>{pending.delete(id);reject(Error("Debugger command timeout"));},timeout);
      pending.set(id,{resolve,reject,timer});
      try{ws.send(JSON.stringify({id,method,params}));}
      catch{clearTimeout(timer);pending.delete(id);reject(Error("Debugger send failed"));}
    });
  }
  async function evaluate(expression,timeout=5000) {
    const value=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},timeout);
    if(value.exceptionDetails)throw Error("Browser observation unavailable");
    return value.result?.value;
  }
  return {send,evaluate,network,guard};
}
async function openPage(controller,path) {
  const target=await controller.send("Target.createTarget",{url:"about:blank"});
  const info=await until(async()=> (await loopback("/json/list")).find(x=>x.id===target.targetId),5000);
  const peer=await connect(info.webSocketDebuggerUrl);
  await peer.send("Page.enable");
  await peer.send("Network.enable",{maxPostDataSize:512});
  await peer.send("Network.setCacheDisabled",{cacheDisabled:true});
  await peer.send("Network.setBypassServiceWorker",{bypass:true});
  await peer.send("Fetch.enable",{patterns:peer.guard.patterns});
  const navigationAt=performance.now();
  await peer.send("Page.navigate",{url:args.origin+path});
  return {...peer,id:target.targetId,path,navigationAt};
}
async function owned(page) {
  return page.evaluate("location.origin === "+JSON.stringify(args.origin)+
    " && location.pathname === "+JSON.stringify(page.path.split("?")[0])+
    " && location.search === "+JSON.stringify(page.path.includes("?")?"?"+page.path.split("?")[1]:""));
}
async function activate(controller,page) {
  await controller.send("Target.activateTarget",{targetId:page.id});
  await until(async()=>await page.evaluate("document.visibilityState")==="visible",5000);
}
async function requireHidden(page) {
  await until(async()=>await page.evaluate("document.visibilityState")==="hidden",5000);
}
async function read(page,expression,timeout=5000) {
  assert.ok(await owned(page),"Unexpected page identity");
  return page.evaluate(expression,timeout);
}
async function click(page,selector,label) {
  const position=await read(page,`(()=>{const a=[...document.querySelectorAll(${JSON.stringify(selector)})].filter(e=>
    (${JSON.stringify(label)}===null||e.textContent.trim()===${JSON.stringify(label)})&&!e.disabled&&e.getClientRects().length);
    if(a.length!==1)return null;const el=a[0];el.scrollIntoView({block:"center"});
    const r=el.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;
    return el.contains(document.elementFromPoint(x,y))?{x,y}:null;})()`);
  assert.ok(position,"Exact visible control unavailable");
  await page.send("Input.dispatchMouseEvent",{type:"mouseMoved",...position});
  await page.send("Input.dispatchMouseEvent",{type:"mousePressed",...position,button:"left",buttons:1,clickCount:1});
  await page.send("Input.dispatchMouseEvent",{type:"mouseReleased",...position,button:"left",buttons:0,clickCount:1});
}
const videoExpression=`(()=>{const v=document.querySelector("#livestream-video");
  return v?{ready:v.readyState>=2&&!v.paused&&!v.ended,time:v.currentTime,
  width:v.videoWidth,height:v.videoHeight}:null;})()`;
const rdpExpression=`(()=>{try{const f=document.querySelector('iframe[title="ClientFlow Remote Desktop"]');
  const d=f?.contentDocument,c=d?.getElementById("canvas"),s=d?.getElementById("status"),v=d?.getElementById("viewport");
  if(!c||!s||!v||d.location.origin!==location.origin||d.location.pathname!=="/native-rdp/viewer.html"||
    d.location.search||d.location.hash||c.tagName!=="CANVAS"||!v.contains(c))return null;
  const scale=Math.min(1,v.clientWidth/c.width,v.clientHeight/c.height);
  const w=Math.max(1,Math.floor(c.width*scale)),h=Math.max(1,Math.floor(c.height*scale));
  const rect=c.getBoundingClientRect();
  const fitReady=document.visibilityState==="visible"&&v.clientWidth>0&&v.clientHeight>0&&
    c.style.getPropertyValue("--rdp-fit-width")===w+"px"&&c.style.getPropertyValue("--rdp-fit-height")===h+"px"&&
    Math.abs(rect.width-w)<=1&&Math.abs(rect.height-h)<=1;
  return {connected:s.hidden===true,documentEpoch:f.contentWindow.performance.timeOrigin,
  width:c.width,height:c.height,fitReady};}catch{return null;}})()`;
// Two compositor-presented video frames from the same real element. A seek,
// a resolved play() promise or media-clock movement alone is insufficient.
const videoFramesExpression=`(()=>new Promise(resolve=>{
  const v=document.querySelector("#livestream-video");
  if(!v||document.visibilityState!=="visible"||typeof v.requestVideoFrameCallback!=="function")return resolve(null);
  let first=null,handle=null,done=false;
  const finish=value=>{if(done)return;done=true;clearTimeout(timer);
    if(handle!==null)v.cancelVideoFrameCallback(handle);resolve(value);};
  const timer=setTimeout(()=>finish(null),1800);
  const frame=(_now,meta)=>{
    handle=null;
    if(!v.isConnected||document.querySelector("#livestream-video")!==v||
       document.visibilityState!=="visible"||v.seeking||v.paused||v.ended||v.readyState<2)
      return finish(null);
    const sample={ready:true,time:meta.mediaTime,presentedFrames:meta.presentedFrames,
      width:v.videoWidth,height:v.videoHeight};
    if(!first)first=sample;
    else if(sample.time>first.time+0.15)return finish({first,last:sample});
    handle=v.requestVideoFrameCallback(frame);
  };
  handle=v.requestVideoFrameCallback(frame);
}))()`;
async function videoAdvances(page,ms=12000) {
  return until(async()=>{
    const pair=await read(page,videoFramesExpression);
    return pair&&advancingVideo(pair.first,pair.last)?pair.last:false;
  },ms);
}
async function rdpReady(page) {
  const expected=reportedRdpGeometry((await freshProjection(page,"control_room",0,20000)).value,args.clientId);
  const ready=createRdpReadiness(expected,()=>performance.now());
  const stable=await until(async()=>ready(await read(page,rdpExpression)),90000);
  console.error("I492_RD_STABLE="+JSON.stringify({width:stable.width,height:stable.height}));
  return stable;
}
async function requirePreservedRdp(page,initial,message="RD connection changed") {
  const observed=await read(page,rdpExpression);
  console.error("I492_RD_COMPARISON="+JSON.stringify(rdpComparison(initial,observed)));
  assert.ok(sameRdp(initial,observed),message);
}
async function overlay(page) {
  return read(page,`(()=>{const e=document.querySelector('[data-testid="desktop-livestream-restart"]');
    return Boolean(e&&e.getClientRects().length&&e.textContent.trim()==="Start livestream");})()`);
}
async function verifyFrontend(page) {
  const ok=await read(page,`(async()=>{const r=await fetch("/release.json",{cache:"no-store",redirect:"error"});
    if(!r.ok)return false;const v=await r.json();return v.product==="PlanIQ Display"&&
      v.component==="frontend"&&v.commit===${JSON.stringify(args.commit)};})()`);
  assert.equal(ok,true,"Frontend commit differs");
}
async function checkpoint(page) {
  const url=liveOperatorEvidenceUrl(args,"checkpoint")+
    (challenge?"?challenge="+challenge:"");
  const value=await read(page,`(async()=>{const r=await fetch(${JSON.stringify(url)},
    {credentials:"same-origin",mode:"same-origin",cache:"no-store",redirect:"error",signal:AbortSignal.timeout(15000)});
    return {status:r.status,value:r.status===200?await r.json():null};})()`,17000);
  if(checkpointResponsePending(value))return null;
  const body=value.value;
  if(!challenge)return validateCheckpoint(body,args);
  assert.ok(body&&Object.keys(body).sort().join(",")==="challenge,checkpoint,mac"&&
    body.challenge===challenge&&/^[a-f0-9]{64}$/.test(body.mac));
  const result=validateCheckpoint(body.checkpoint,args);
  // Only keep the selected observations (bounded; old retry envelopes are
  // discarded). No access token, cookie, media body or private key in CDP.
  if(envelopes.size>=32)envelopes.delete(envelopes.keys().next().value);
  envelopes.set(result,body);
  return result;
}
async function liveCheckpoint(page,phase,expected=null) {
  const started=performance.now();
  let attempt=0;
  return until(async()=>{
    const attemptStarted=performance.now();
    ++attempt;
    let result,outcome;
    try {
      result=await checkpoint(page);
      outcome=checkpointAttemptOutcome(result,phase,expected);
    } catch(error) {
      // No response body, request URL, challenge, or exception text.
      console.error("I497_CHECKPOINT_ATTEMPT="+JSON.stringify({phase,attempt,
        outcome:"denied",elapsed_ms:Math.round(performance.now()-attemptStarted),
        total_ms:Math.round(performance.now()-started)}));
      throw error;
    }
    console.error("I497_CHECKPOINT_ATTEMPT="+JSON.stringify({phase,attempt,outcome,
      elapsed_ms:Math.round(performance.now()-attemptStarted),
      total_ms:Math.round(performance.now()-started)}));
    if(outcome==="ready")return result;
    await delay(3000);
    return false;
  },30000);
}
// Retrieve only the exact completed browser GET, not a second API fetch.
// The locator is a local CDP request ID; no auth or write bodies are read.
async function freshProjection(page,key,mark,waitMs=18000) {
  assert.ok(Number.isFinite(waitMs)&&waitMs>0&&waitMs<=70000,"Invalid read observation budget");
  const locator=await until(()=>page.network.latestProjectionRequest(key,mark),waitMs);
  const response=await page.send("Network.getResponseBody",{requestId:locator.requestId});
  assert.ok(typeof response.body==="string"&&response.body.length<=2*1024*1024);
  const raw=response.base64Encoded?Buffer.from(response.body,"base64").toString("utf8"):response.body;
  return {sequence:locator.sequence,value:JSON.parse(raw)};
}
async function matchRendered(page,expression) {
  await until(()=>read(page,expression),12000);
}
function rowExpression(pairs,kind="ordinary") {
  return `(()=>{const visible=e=>Boolean(e&&e.getClientRects().length&&getComputedStyle(e).visibility==="visible");
    const text=e=>e?.innerText?.trim()||"";
    const labels=[...document.querySelectorAll(".control-room-data-panel .MuiTypography-root")];
    const pairs=${JSON.stringify(pairs)},kind=${JSON.stringify(kind)};
    return pairs.every(([label,value])=>labels.some(e=>{
      if(!visible(e)||text(e).toLocaleLowerCase("da-DK")!==label.toLocaleLowerCase("da-DK"))return false;
      const candidate=kind==="diagnostic"?e.parentElement?.parentElement?.nextElementSibling:e.nextElementSibling;
      return visible(candidate)&&text(candidate)===value;
    }));})()`;
}
async function matchSystem(page,model) {
  const raw=JSON.stringify(model.reportedAt);
  await matchRendered(page,`(()=>{const raw=${raw};const date=new Date(/(?:Z|[+-]\\d\\d:?\\d\\d)$/i.test(raw)?raw:raw+"Z");
    const expected=new Intl.DateTimeFormat("da-DK",{timeZone:"Europe/Copenhagen",day:"2-digit",
      month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(date);
    return ${rowExpression([["Forbindelse","Online"],["Installeret version",model.version],
      ["Installeret Ubuntu",model.ubuntuVersion],["Tilgængelige pakker",String(model.ubuntuCount)],
      ["Tilgængelige opdateringer",String(model.firmwareCount)]])}&&
      [...document.querySelectorAll(".control-room-data-panel .MuiTypography-root")].some(e=>
        e.getClientRects().length&&e.innerText.trim().toLocaleLowerCase("da-DK")==="sidst set"&&
        e.nextElementSibling?.innerText.trim()===expected);})()`);
}
async function matchNetwork(page,model){
  await matchRendered(page,rowExpression([["Forbindelse",model.networkType],
    ["IP-adresse",model.networkIp],["Interface",model.networkInterface]]));
}
async function matchConfig(page,model){
  await matchRendered(page,`(()=>{const field=label=>{const labels=[...document.querySelectorAll("label[for]")].filter(
    e=>e.getClientRects().length&&e.innerText.trim()===label);
    if(labels.length!==1)return null;return document.getElementById(labels[0].htmlFor);};
    return field("Kiosk URL")?.value===${JSON.stringify(model.kioskUrl)}&&
      field("Automatisk browser refresh (sek.)")?.value===${JSON.stringify(model.refreshInterval)};})()`);
}
async function matchDiagnostics(page,model,media){
  await click(page,"button","Vis driftsoplysninger");
  await matchRendered(page,rowExpression([["ClientFlow version","v"+model.version],
    ["Fuldskærm","Ja"],["Tidszone",model.timezone],["NTP aktiveret","Ja"],
    ["NTP synkroniseret","Ja"],["Klientens UTC-tid",model.clientTimeLabel],
    ["Backend sync","active"],["Browser Guard","active"],
    ["Fjernskrivebord","active"],["Ubuntu updates",model.ubuntuLabel],
    ["Livestream",media]],"diagnostic"));
}
async function matchRelease(page,model){
  await matchRendered(page,`(()=>{const expected=${JSON.stringify(model)};
    const t=document.body.innerText;
    return t.includes("Live-status aktiv")&&t.includes("Standardversion: "+expected.stable)&&
      t.includes("Klientoversigt ("+expected.count+")")&&
      document.querySelectorAll('section[aria-label="Opdatering"]').length===1&&
      document.querySelectorAll('section[aria-label="Rollback"]').length===1;})()`);
}
async function matchFleetRow(page,model){
  const label="Klientoversigt ("+model.count+")";
  await click(page,'[role="button"],button',label);
  const inputLabel="Søg klient, organisation eller version";
  const position=await until(()=>read(page,`(()=>{const labels=[...document.querySelectorAll("label[for]")].filter(
    e=>e.getClientRects().length&&e.innerText.trim()===${JSON.stringify(inputLabel)});
    if(labels.length!==1)return null;
    const input=document.getElementById(labels[0].htmlFor);
    if(!input||input.value!=="")return null;
    input.scrollIntoView({block:"center"});const r=input.getBoundingClientRect();
    const x=r.left+r.width/2,y=r.top+r.height/2;
    return document.elementFromPoint(x,y)===input?{x,y}:null;})()`),12000);
  await page.send("Input.dispatchMouseEvent",{type:"mousePressed",...position,button:"left",buttons:1,clickCount:1});
  await page.send("Input.dispatchMouseEvent",{type:"mouseReleased",...position,button:"left",buttons:0,clickCount:1});
  await page.send("Input.insertText",{text:model.search});
  await matchRendered(page,`(()=>{const expected=${JSON.stringify(model)};
    const rows=[...document.querySelectorAll('table[aria-label="ClientFlow klientoversigt"] tbody tr')]
      .filter(e=>e.getClientRects().length);
    if(rows.length!==1)return false;
    const cells=rows[0].querySelectorAll("td");
    return cells.length===4&&cells[0].firstElementChild?.innerText.trim()===expected.name&&
      cells[1].childNodes[0]?.textContent.trim()===expected.version&&cells[3].innerText.trim()==="Ingen aktiv";})()`);
}
async function recoverHistoricalReceipts(page){
  const url=liveOperatorEvidenceUrl(args,"order-receipts");
  const admission=await read(page,`(async()=>{const r=await fetch(${JSON.stringify(url)},
    {credentials:"same-origin",mode:"same-origin",cache:"no-store",redirect:"error",signal:AbortSignal.timeout(15000)});
    return {status:r.status,keyId:r.headers.get("X-ClientFlow-Operator-Key-Id"),
      runtime:r.headers.get("X-ClientFlow-Runtime-Commit"),inventory:r.status===200?await r.json():null};})()`,17000);
  const localKeyId=createHash("sha256").update(Buffer.from(publicKeyHex(signer),"hex")).digest("hex");
  const inventory=requireTrustedHistoryAdmission(admission,localKeyId,args.backendCommit);
  assert.ok(inventory&&inventory.client_id===args.clientId&&Number.isSafeInteger(inventory.actor_id)&&
    inventory.actor_id>0&&inventory.deployment_authorized===false&&inventory.promotion_authorized===false);
  assert.deepEqual(Object.keys(inventory.locators).sort(),["local","server","update"]);
  for(const kind of ["update","server","local"]){
    const value=inventory.locators[kind];
    if(value===null)continue; // absence is explicitly retained in signed report
    const key=kind==="update"?receiptStorageKey(inventory.actor_id):selectedReceiptKey(inventory.actor_id);
    const locator=kind==="update"?pendingOrderLocator(value.request_id,value.target_release_id,value.targets):selectedLocator(value);
    if(kind==="update")assert.ok(locator.targets.some(row=>row.client_id===args.clientId));
    else assert.ok(locator.client_id===args.clientId&&locator.installation_source===kind);
    const mark=page.network.watchOrderReceipt(kind,locator.request_id);
    // Restore only the authentic historical locator in the disposable
    // profile, as if a previous response had been lost. Never create an
    // order, touch the user's normal browser or inject a login.
    assert.equal(await read(page,`(()=>{const key=${JSON.stringify(key)};
      if(localStorage.getItem(key)!==null)return false;
      localStorage.setItem(key,${JSON.stringify(JSON.stringify(locator))});return true;})()`),true);
    await page.send("Page.reload",{ignoreCache:true});
    await until(()=>owned(page),20000);
    await verifyFrontend(page);
    await until(()=>page.network.after("order_receipt",mark),20000);
    const message=kind==="update"?"Tidligere kvittering genfundet. Reference: "+locator.request_id:
      "Rollbackbestillingen er journalført. Følg status i klientoversigten.";
    await until(()=>read(page,`document.body.innerText.includes(${JSON.stringify(message)})&&
      localStorage.getItem(${JSON.stringify(key)})===null`),20000);
    page.guard.assertClean();
    assert.ok(!page.network.orderWriteSeen(),"Unexpected new release order");
    orderReceipts[kind]=locator.request_id;
  }
}
async function controlTab(page,tab,content,readKey) {
  await activate(controller,page);
  await until(()=>read(page,`[...document.querySelectorAll('[role="tab"]')].some(e=>e.textContent.trim()===${JSON.stringify(tab)})`),10000);
  const mark=page.network.mark();
  await click(page,'[role="tab"]',tab);
  await until(()=>read(page,`(()=>{const tabs=[...document.querySelectorAll('[role="tab"]')];
    return tabs.some(e=>e.textContent.trim()===${JSON.stringify(tab)}&&e.getAttribute("aria-selected")==="true")
      &&document.body.innerText.includes(${JSON.stringify(content)});})()`),15000);
  return freshProjection(page,readKey,mark,25000);
}
async function observeAbsoluteExpiry(page,deadline,resumedViewer) {
  // The actual application start is bracketed by navigation and the first
  // completed heartbeat's request start, not by the first displayed frame.
  // Never claim an exact wall-clock boundary from this interval alone.
  const expiryMark=page.network.mark();
  assert.ok(performance.now()<deadline.earliest-1000,"Insufficient time to observe expiry");
  let lastVisibleAt=performance.now();
  await until(async()=>{
    const state=await read(page,`(()=>{const e=document.querySelector('[data-testid="desktop-livestream-restart"]');
      return {visible:document.visibilityState==="visible",
        expired:Boolean(e&&e.getClientRects().length&&e.textContent.trim()==="Start livestream")};})()`);
    assert.equal(state?.visible,true,"Absolute expiry page became hidden");
    if(state.expired)return true;
    lastVisibleAt=performance.now();
    return false;
  },Math.max(1,deadline.latest-performance.now()));
  const expiredAt=performance.now();
  assert.ok(lastVisibleAt>=deadline.earliest-1000&&expiredAt>=deadline.earliest&&
    expiredAt<=deadline.latest,"Absolute expiry not bounded by original viewing period");
  const stopped=await read(page,videoExpression);
  assert.ok(!stopped?.ready,"Expired video still playing");
  await until(()=>page.network.viewerRequestsSince(expiryMark).some(row=>row.completedAt!==null&&
    row.key==="viewer_leave"&&row.viewer?.source==="desktop_absolute_timeout"),10000);
  requireViewerRetirement(page.network.viewerRequestsSince(expiryMark),resumedViewer,
    "desktop_absolute_timeout",deadline.earliest,deadline.latest);
  assert.ok(await read(page,`(()=>{const e=document.querySelector('[data-testid="desktop-livestream-restart"]');
    const canvases=[...e.parentElement.children].filter(c=>c.tagName==="CANVAS"&&c.getAttribute("aria-hidden")==="true");
    return canvases.some(c=>c.width>=16&&c.height>=16&&c.getClientRects().length>0);})()`),
    "Frozen frame canvas not present");
}

async function observeSystemRefresh(page) {
  const firstSystem=controlProjection((await controlTab(page,"System","Opdateringer","control_room")).value,args.clientId);
  await matchSystem(page,firstSystem);
  let refreshMarkSystem=page.network.mark();
  // Stable fallback is 60s. The automatic proof has one total deadline,
  // not a shorter per-read deadline nested inside a longer retry loop.
  const refreshDeadline=performance.now()+70000;
  let nextSystem=null;
  while(performance.now()<refreshDeadline){
    const result=await freshProjection(page,"control_room",refreshMarkSystem,
      refreshDeadline-performance.now());
    refreshMarkSystem=result.sequence;
    const model=controlProjection(result.value,args.clientId);
    assert.ok(model.boot===firstSystem.boot&&model.version===firstSystem.version,"Client epoch changed");
    if(newerControl(firstSystem,model)){nextSystem=model;break;}
  }
  assert.ok(nextSystem&&performance.now()<=refreshDeadline,"Automatic measured refresh deadline exceeded");
  await matchSystem(page,nextSystem);
  return nextSystem;
}

let controller;
try {
  requireLiveOperatorDeployment(args);
  requireDedicatedAccount();
  if(signerPath)signer=await loadSigner(signerPath);
  stage="pre_login_frontend_identity";
  await verifyLiveOperatorPreflight(args);
  stage="pre_login_profile";
  profile=await mkdtemp(join(tmpdir(),"planiq-live-operator-"));
  const chromeEnvironment=liveOperatorChromeEnvironment(process.env);
  stage="pre_login_chromium";
  browser=spawn(args.chrome,["--no-first-run","--no-default-browser-check",
    "--disable-background-networking","--remote-debugging-address=127.0.0.1",
    "--remote-debugging-port=0","--user-data-dir="+profile,"about:blank"],{stdio:"ignore",env:chromeEnvironment});
  browser.on("error",()=>{});
  debugPort=await until(async()=>{
    if(browser.exitCode!==null)throw Error("Chrome exited");
    try{const p=Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0]);
      return Number.isInteger(p)&&p>0&&p<65536?p:false;}catch{return false;}
  },20000);
  stage="pre_login_debugger";
  controller=await connect((await loopback("/json/version")).webSocketDebuggerUrl);
  stage="ordinary_login";
  const release=await openPage(controller,"/administration?section=clientflow-releases");
  await activate(controller,release);
  await until(()=>release.evaluate("location.origin === "+JSON.stringify(args.origin)),20000);
  console.error("Log ind normalt på display.planiq.dk i det separate Chrome-vindue. Ingen adgangskode eller token læses af værktøjet.");
  // A normal login can redirect to home on the canonical origin. Do not
  // navigate until auth/me has actually succeeded; abort foreign login.
  await waitForOrdinaryLogin({network:release.network,origin:args.origin,
    locationState:()=>release.evaluate("({origin:location.origin,pathname:location.pathname,search:location.search,hash:location.hash})"),
    reload:()=>release.send("Page.reload",{ignoreCache:true}),now:()=>performance.now(),sleep:delay,
    progress:value=>console.error("I494_LOGIN_PHASE="+value),
    report:value=>console.error("I492_LOGIN="+JSON.stringify(value))});
  const releaseMark=release.network.mark();
  await release.send("Page.navigate",{url:args.origin+release.path});
  stage="release_administration";
  await until(()=>owned(release),30000);
  await activate(controller,release);
  await verifyFrontend(release);
  const releaseFirst=releaseProjection((await freshProjection(release,"release_administration",releaseMark)).value,args.clientId);
  await matchRelease(release,releaseFirst);
  const refreshMark=release.network.mark();
  await click(release,'button[aria-label="Opdater ClientFlow releaseadministration"]',null);
  const releaseLast=releaseProjection((await freshProjection(release,"release_administration",refreshMark)).value,args.clientId);
  assert.ok(sameRelease(releaseFirst,releaseLast),"Release policy or inventory changed during read-only verification");
  await matchRelease(release,releaseLast);
  await matchFleetRow(release,releaseLast);
  administrativeObservations.release_rendered_catalog_and_client=true;
  administrativeObservations.release_read_only_refresh=true;
  if(signer){
    stage="historical_order_receipts";
    await recoverHistoricalReceipts(release);
  }
  observations.release_administration=true;
  stage="server_baseline";
  const baseline=await liveCheckpoint(release,"baseline");
  assert.equal(baseline.rd_present,false,"Close any previous ordinary RD session before the test");
  assert.equal(baseline.rd,null,"Unexpected baseline RD receipt");
  stage="rd_connection";
  const rd=await openPage(controller,"/remote-desktop/"+args.clientId);
  await until(()=>owned(rd),20000);
  await activate(controller,rd);
  const initialRd=await rdpReady(rd);
  observations.rd_connection=true;
  stage="livestream_initial_playback";
  const client=await openPage(controller,"/clients/"+args.clientId);
  await until(()=>owned(client),20000);
  await activate(controller,client);
  await verifyFrontend(client);
  await requireHidden(rd);
  await videoAdvances(client,45000);
  await until(()=>client.network.after("viewer_heartbeat"),15000);
  const initialViewer=requireViewerHeartbeat(client.network.viewerRequestsSince());
  const deadline=expiryWindow(client.navigationAt,client.network.first("viewer_heartbeat").startedAt);
  await requirePreservedRdp(rd,initialRd);
  observations.livestream_initial_playback=true;
  stage="server_first_overlap";
  const first=await liveCheckpoint(client,"overlap",baseline);
  assert.ok(sameCheckpoint(baseline,first),"Server epoch changed");
  stage="short_real_tab_switch";
  const shortMark=client.network.mark();
  await observeShortTabSwitch({activateOther:()=>activate(controller,rd),
    requireHidden:()=>requireHidden(client),activateClient:()=>activate(controller,client),
    now:()=>performance.now(),sleep:delay,report:value=>console.error("I492_SHORT_BOUNDS="+JSON.stringify(value))});
  assert.equal(await overlay(client),false);
  await videoAdvances(client);
  await until(()=>client.network.viewerRequestsSince(shortMark).some(row=>row.completedAt!==null&&
    row.key==="viewer_heartbeat"&&row.viewer?.source.startsWith("desktop_visible:")),10000);
  requireViewerHeartbeat(client.network.viewerRequestsSince(shortMark),{previous:initialViewer,mode:"warm"});
  await requirePreservedRdp(rd,initialRd);
  observations.short_real_tab_switch=true;
  stage="server_second_overlap";
  const last=await liveCheckpoint(client,"overlap",first);
  assert.ok(sameCheckpoint(first,last)&&first.rd===last.rd&&first.media.generation===last.media.generation&&
    first.media.sequence<last.media.sequence,"No matching server-side concurrent publication");
  stage="hidden_timeout_and_resume";
  const longMark=client.network.mark();
  const longHideStarted=performance.now();
  await activate(controller,rd);
  await requireHidden(client);
  const longHiddenObserved=performance.now();
  await delay(32000);
  await until(async()=>{const v=await read(client,videoExpression);
    return !v?.ready&&client.network.viewerRequestsSince(longMark).some(row=>row.completedAt!==null&&
      row.key==="viewer_leave"&&row.viewer?.source==="desktop_hidden_timeout");},10000);
  requireViewerRetirement(client.network.viewerRequestsSince(longMark),initialViewer,
    "desktop_hidden_timeout",longHideStarted+30000,performance.now());
  const resumeMark=client.network.mark();
  const longShowStarted=performance.now();
  await activate(controller,client);
  const long=hiddenDuration({hideStarted:longHideStarted,hiddenObserved:longHiddenObserved,
    showStarted:longShowStarted,visibleObserved:performance.now()});
  assert.ok(long.minimum>=30000,"Long switch too short");
  assert.equal(await overlay(client),false,"Absolute timeout occurred before resume");
  await videoAdvances(client,20000);
  await until(()=>client.network.after("viewer_heartbeat",resumeMark),10000);
  const resumedViewer=requireViewerHeartbeat(client.network.viewerRequestsSince(resumeMark),
    {previous:initialViewer,mode:"resume"});
  observations.hidden_timeout_and_resume=true;
  stage="absolute_timeout_and_system_refresh";
  // The Livestream section and the Control Room tabs are siblings on this
  // same visible page. Both checks are real and bounded, neither restarts the
  // viewer. Use the natural absolute-viewing wait for System's measured
  // automatic refresh, rather than holding RD open for another serial wait.
  const firstSystem=await observeExpiryAndSystem({
    observeExpiry:()=>observeAbsoluteExpiry(client,deadline,resumedViewer),
    observeSystem:()=>observeSystemRefresh(client),
    report:value=>console.error("I497_PARALLEL_OBSERVATION="+JSON.stringify(value))
  });
  stage="absolute_timeout_and_restart";
  await requirePreservedRdp(rd,initialRd);
  const restartMark=client.network.mark();
  await click(client,'[data-testid="desktop-livestream-restart"]',"Start livestream");
  await videoAdvances(client,30000);
  await until(()=>client.network.after("viewer_heartbeat",restartMark),10000);
  assert.equal(await overlay(client),false);
  requireViewerHeartbeat(client.network.viewerRequestsSince(restartMark),{previous:resumedViewer,mode:"restart"});
  await requirePreservedRdp(rd,initialRd,"RD connection changed during restart");
  observations.absolute_timeout_and_restart=true;
  observations.rd_connection_preserved=true;
  stage="control_room";
  administrativeObservations.control_system_and_update_values=true;
  administrativeObservations.control_automatic_refresh=true;
  observations.control_room_system=true;
  const network=controlProjection((await controlTab(client,"Netværk","Aktiv forbindelse","control_room")).value,args.clientId);
  await matchNetwork(client,network);
  administrativeObservations.control_network_values=true;
  observations.control_room_network=true;
  const config=controlProjection((await controlTab(client,"Konfiguration","Klientens identitet, kiosk og sikkerhed","control_room")).value,args.clientId);
  await matchConfig(client,config);
  administrativeObservations.control_configuration_values=true;
  observations.control_room_configuration=true;
  const diagnosticMark=client.network.mark();
  const media=diagnosticsProjection((await controlTab(client,"Diagnostik","Aktuelle fejl og status","diagnostics")).value,args.clientId);
  const diag=controlProjection((await freshProjection(client,"control_room",diagnosticMark,25000)).value,args.clientId);
  for(const model of [network,config,diag])
    assert.ok(model.boot===firstSystem.boot&&model.version===firstSystem.version,"Client epoch changed");
  await matchDiagnostics(client,diag,media);
  administrativeObservations.control_diagnostics_values=true;
  observations.control_room_diagnostics=true;
  assertAdministrativeObservations(administrativeObservations);
  for(const page of [release,rd,client])page.guard.assertClean();
  await verifyFrontend(client);
  stage="server_final";
  const final=await liveCheckpoint(client,"final",last);
  const checkpoints=[baseline,first,last,final];
  const diagnostic=liveReport({clientId:args.clientId,commit:args.commit,backendCommit:args.backendCommit,
    observations,checkpoints});
  if(!signer)console.log(JSON.stringify(diagnostic));
  else{
    stage="trusted_receipt";
    assert.ok(!release.network.orderWriteSeen()&&!rd.network.orderWriteSeen()&&!client.network.orderWriteSeen(),
      "Unexpected release order during read-only qualification");
    const report={schema_version:3,client_id:args.clientId,frontend_commit:args.commit,
      backend_commit:args.backendCommit,observations,administrative_observations:administrativeObservations,
      order_receipts:orderReceipts,
      checkpoints:checkpoints.map(value=>envelopes.get(value))};
    assert.ok(report.checkpoints.every(Boolean),"Missing server-signed checkpoint");
    const signature=sign(null,Buffer.from("clientflow/operator-browser-report/v3\0"+canonical(report),"ascii"),signer).toString("hex");
    const url=liveOperatorEvidenceUrl(args,"receipt");
    const body=JSON.stringify({report,signature});
    client.guard.arm();
    const result=await read(client,`(async()=>{const r=await fetch(${JSON.stringify(url)},
      {method:"POST",credentials:"same-origin",mode:"same-origin",cache:"no-store",redirect:"error",headers:{"Content-Type":"application/json"},
       body:${JSON.stringify(body)},signal:AbortSignal.timeout(15000)});
      return r.ok?await r.json():null;})()`,17000);
    assert.ok(result?.trusted_browser_receipt_verified===true&&result.physical_qualification===false&&
      result.promotion_authorized===false&&result.deployment_authorized===false&&
      /^[a-f0-9-]{36}$/.test(result.receipt_id));
    client.guard.assertConsumed();
    for(const page of [release,rd,client])page.guard.assertClean();
    console.log(JSON.stringify({...diagnostic,trusted_browser_receipt_verified:true,receipt_id:result.receipt_id}));
  }
}catch{
  // Never print CDP errors, HTML, URLs, credentials or application payloads.
  console.error("LIVE_OPERATOR_BROWSER_NOT_OBSERVED stage="+stage);
  process.exitCode=1;
}finally{
  if(controller)try{await controller.send("Browser.close");}catch{}
  for(const peer of peers)peer.close();
  if(browser&&browser.exitCode===null){browser.kill("SIGTERM");await delay(1000);
    if(browser.exitCode===null)browser.kill("SIGKILL");}
  if(profile)await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200});
}
