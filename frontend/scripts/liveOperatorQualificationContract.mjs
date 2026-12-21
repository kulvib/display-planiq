// Live browser observations are not release authority. Keep this contract
// independent of Chrome and of user credentials so CI can exercise it.
import assert from "node:assert/strict";

export function parseLiveArguments(args) {
  const keys = new Set(["--origin", "--api-origin", "--client", "--commit", "--backend-commit", "--chrome"]);
  const values = {};
  assert.equal(args.length, keys.size * 2, "All six arguments are required");
  for (let i=0;i<args.length;i+=2) {
    assert.ok(keys.delete(args[i]), "Unknown or duplicate argument");
    values[args[i].slice(2)] = args[i+1];
  }
  function origin(value) {
    const url = new URL(value);
    assert.ok(url.protocol==="https:" && !url.username && !url.password &&
      url.pathname==="/" && !url.search && !url.hash, "Exact HTTPS origin required");
    return url.origin;
  }
  assert.match(values.client,/^[1-9][0-9]{0,9}$/);
  assert.match(values.commit,/^[a-f0-9]{40}$/);
  assert.match(values["backend-commit"],/^[a-f0-9]{40}$/);
  assert.ok(values.chrome.startsWith("/") && !values.chrome.includes("\\0"),
    "Absolute Chrome executable required");
  return {origin:origin(values.origin),apiOrigin:origin(values["api-origin"]),
    clientId:Number(values.client),commit:values.commit,backendCommit:values["backend-commit"],chrome:values.chrome};
}

// The parser also supports synthetic contract fixtures. The actual headed
// runner must separately admit only the canonical live deployment before
// any browser or ordinary login is started.
export function requireLiveOperatorDeployment(config) {
  assert.ok(config?.origin==="https://display.planiq.dk" &&
    config.apiOrigin==="https://api.display.planiq.dk" &&
    /^[a-f0-9]{40}$/.test(config.commit) && config.commit===config.backendCommit &&
    Number.isSafeInteger(config.clientId) && config.clientId>0 &&
    config.clientId<=2147483647,"Exact reviewed live deployment required");
  return config;
}

// Headed Chrome needs the dedicated account's graphical session, not the
// runner's process credentials or arbitrary code-injection environment.
export function liveOperatorChromeEnvironment(env) {
  const keys=["PATH","HOME","LANG","LANGUAGE","LC_ALL","LC_CTYPE","LC_MESSAGES",
    "LC_TIME","LC_NUMERIC","LC_COLLATE","LC_MONETARY","LC_PAPER","LC_NAME",
    "LC_ADDRESS","LC_TELEPHONE","LC_MEASUREMENT","LC_IDENTIFICATION",
    "TMPDIR","TMP","TEMP","TZ","DISPLAY","WAYLAND_DISPLAY","XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE","XDG_CURRENT_DESKTOP","XDG_DATA_DIRS",
    "DBUS_SESSION_BUS_ADDRESS","XAUTHORITY"];
  return Object.fromEntries(keys.filter(k=>typeof env[k]==="string"&&env[k].length>0)
    .map(k=>[k,env[k]]));
}

// No credential or redirect, no user login before the exact public frontend
// metadata is confirmed. Browser-side revalidation remains mandatory.
export async function verifyLiveOperatorPreflight(config,transport=fetch) {
  requireLiveOperatorDeployment(config);
  const url=config.origin+"/release.json";
  const response=await transport(url,{method:"GET",credentials:"omit",
    cache:"no-store",redirect:"error",signal:AbortSignal.timeout(10000),
    headers:{Accept:"application/json"}});
  if(response.status!==200 || response.url!==url ||
     !/^application\/json(?:\s*;|$)/i.test(response.headers.get("content-type")||"")){
    await response.body?.cancel();
    throw Error("Exact frontend identity unavailable");
  }
  assert.ok(response.body,"Frontend metadata unavailable");
  const reader=response.body.getReader();
  const chunks=[];let size=0;
  try{
    for(;;){
      const {done,value}=await reader.read();
      if(done)break;
      size+=value.byteLength;
      assert.ok(size<=16384,"Frontend metadata exceeds bound");
      chunks.push(Buffer.from(value));
    }
  }finally{await reader.cancel();reader.releaseLock();}
  const value=JSON.parse(Buffer.concat(chunks).toString("utf8"));
  assert.ok(value?.product==="PlanIQ Display"&&value.component==="frontend"&&
    value.commit===config.commit,"Exact frontend commit differs");
  return true;
}

// The normal login/refresh is same-origin and the HttpOnly access cookie
// is host-only. Evidence-only fetches have no in-memory bearer token. Use
// the existing frontend /api rewrite, never copy or export credentials.
export function liveOperatorEvidenceUrl({origin,clientId},operation) {
  assert.ok(["checkpoint","order-receipts","receipt"].includes(operation)&&
    Number.isSafeInteger(clientId)&&clientId>0);
  const base=new URL(origin);
  assert.ok(base.protocol==="https:"&&base.origin===origin&&!base.username&&!base.password);
  return origin+"/api/clientflow/release-administration/live-browser-"+operation+"/"+clientId;
}

// Admission metadata is not a credential and cannot authorize any action.
// Match the actual server-registered key to the locally loaded private key
// before recovering history or opening ordinary RD/Livestream sessions.
export function requireTrustedHistoryAdmission(value,keyId,commit) {
  assert.ok(/^[a-f0-9]{64}$/.test(keyId)&&/^[a-f0-9]{40}$/.test(commit));
  assert.ok(value?.status===200&&value.keyId===keyId&&value.runtime===commit&&
    value.inventory&&typeof value.inventory==="object"&&!Array.isArray(value.inventory),
    "Trusted browser admission unavailable or key/runtime differs");
  return value.inventory;
}

// Only current-evidence pending is retryable. Authentication, missing
// provisioned trust, throttling and unexpected transport errors fail closed.
export function checkpointResponsePending(value) {
  assert.ok(value&&Number.isInteger(value.status),"Checkpoint response unavailable");
  if(value.status===409&&value.value===null)return true;
  assert.ok(value.status===200&&value.value&&typeof value.value==="object",
    "Checkpoint admission denied");
  return false;
}

export function checkpointReady(value,phase,expected=null) {
  assert.ok(["baseline","overlap","final"].includes(phase));
  if(value===null)return false;
  if(phase==="baseline"){
    assert.ok(expected===null&&!value.rd_present&&value.rd===null,
      "Close any previous ordinary RD session before the test");
    return true;
  }
  assert.ok(expected&&sameCheckpoint(expected,value),"Server epoch changed");
  // A control session can exist before its independently journalled relay.
  // Never accept it as a connected checkpoint or replace an earlier relay.
  if(!value.rd_present||value.rd===null)return false;
  if(expected.rd!==null)assert.equal(value.rd,expected.rd,"Ordinary relay changed");
  if(phase==="overlap"){
    if(!value.media)return false;
    if(expected.media){
      assert.equal(value.media.generation,expected.media.generation,"Media generation changed");
      if(value.media.sequence<=expected.media.sequence)return false;
    }
  }
  return true;
}


// Report only bounded, content-free status. The existing readiness predicate
// remains the sole admission decision (including epoch and media comparisons).
export function checkpointAttemptOutcome(value,phase,expected=null) {
  if(checkpointReady(value,phase,expected))return "ready";
  if(value===null)return "server_pending";
  if(!value.rd_present||value.rd===null)return "rd_pending";
  if(!value.media)return "media_pending";
  return "media_advance_pending";
}

// System-panel rendering and the absolute viewer deadline are independent
// same-document observations. Drain both bounded tasks before any restart
// click or signature, even if one failed. Never substitute one for the other.
export async function observeExpiryAndSystem({observeExpiry,observeSystem,report=()=>{}}) {
  const tasks=[["absolute_expiry",observeExpiry],["system_refresh",observeSystem]];
  const results=await Promise.allSettled(tasks.map(async ([phase,observe])=>{
    try {
      const result=await observe();
      report({phase,result:"observed"});
      return result;
    } catch(error) {
      report({phase,result:"not_observed"});
      throw error;
    }
  }));
  for(const result of results)if(result.status==="rejected")throw result.reason;
  return results[1].value;
}

// Intercept release-namespace writes before network dispatch, including
// the same-origin proxy. Only one exact evidence POST may be armed by
// the trusted runner after its observations have completed.
export function createReleaseWriteGuard({origin,apiOrigin,clientId}) {
  const origins=new Set([origin,apiOrigin]);
  const receiptUrl=liveOperatorEvidenceUrl({origin,clientId},"receipt");
  let armed=false,used=false,blocked=false;
  const patterns=[...origins].flatMap(base=>[
    {urlPattern:base+"/api/clientflow/*",requestStage:"Request"},
    {urlPattern:base+"/api/clients/*/clientflow-deployments*",requestStage:"Request"},
  ]);
  return {patterns,arm(){
    assert.ok(!armed&&!used&&!blocked,"Receipt admission unavailable");
    armed=true;
  },decide(url,method){
    let u;
    try{u=new URL(url);}catch{blocked=true;return false;}
    if(!origins.has(u.origin)||u.username||u.password){blocked=true;return false;}
    if(["GET","HEAD","OPTIONS"].includes(method))return true;
    if(armed&&!used&&method==="POST"&&u.href===receiptUrl&&
        url===receiptUrl&&!u.search&&!u.hash){
      used=true;armed=false;return true;
    }
    blocked=true;armed=false;return false;
  },failed(){blocked=true;armed=false;},assertClean(){
    assert.ok(!blocked,"Unexpected release namespace write or interception failure");
  },assertConsumed(){
    assert.ok(used&&!armed&&!blocked,"Exact evidence POST was not admitted");
  }};
}

function operationKey(url,method,apiOrigin,clientId,origin) {
  try {
    const u=new URL(url);
    if(u.username || u.password)return null;
    // Normal sign-in uses the canonical frontend same-origin API rewrite.
    // Admit only the exact token POST at either configured origin; never
    // broaden any of the authenticated read/operation paths.
    if(method==="POST"&&(url===apiOrigin+"/api/auth/token" ||
      (typeof origin==="string"&&url===origin+"/api/auth/token")))return "ordinary_login";
    if(u.origin!==apiOrigin)return null;
    const paths=method==="GET"?new Map([
      ["/api/auth/me","auth"],
      ["/api/clients/"+clientId+"/chrome-status","control_room"],
      ["/api/clients/"+clientId+"/livestream-diagnostics","diagnostics"],
      ["/api/clientflow/release-administration","release_administration"],
    ]):method==="POST"?new Map([
      ["/api/livestream-v2/hls/"+clientId+"/viewer-heartbeat","viewer_heartbeat"],
      ["/api/livestream-v2/hls/"+clientId+"/viewer-leave","viewer_leave"],
    ]):null;
    return paths?.get(u.pathname)||null;
  }catch{return null;}
}
function freshResponse(response) {
  return response?.status===200 && !response.fromDiskCache &&
    !response.fromServiceWorker && !response.fromPrefetchCache;
}
export function exactApiRead(response,apiOrigin,clientId) {
  return freshResponse(response)?operationKey(response.url,"GET",apiOrigin,clientId):null;
}

// The CDP transport supplies events, not application success flags. Count
// only exact request/response pairs which finish after a new request started.
// No request/response body, headers, raw URLs or credentials are retained.
// Only allowlisted lifecycle request fields are retained in memory.
// Never read heartbeat response bodies, which contain media capabilities.
function viewerRequest(key,request) {
  if(typeof request?.postData!=="string"||request.postData.length>512)return null;
  let value;
  try{value=JSON.parse(request.postData);}catch{return null;}
  if(!value||Object.keys(value).sort().join(",")!=="source,viewer_id"||
      typeof value.viewer_id!=="string"||typeof value.source!=="string")return null;
  const id=/^cf-viewer-v3-([a-f0-9]{32})-([a-f0-9]{32})$/.exec(value.viewer_id);
  if(!id)return null;
  if(key==="viewer_heartbeat"&&!/^desktop_(visible|hidden):[0-9]{1,10}$/.test(value.source))return null;
  if(key==="viewer_leave"&&!/^(desktop_(absolute_timeout|hidden_timeout|inactive)|client_details_livestream_(leave|late_heartbeat|pagehide|beforeunload|unmount))$/.test(value.source))return null;
  return {id:value.viewer_id,group:id[1],root:id[1]===id[2],source:value.source};
}

export function requireViewerHeartbeat(rows,{previous=null,mode="initial"}={}) {
  assert.ok(Array.isArray(rows)&&rows.every(r=>r.viewer!==null),"Viewer request identity missing");
  assert.ok(["initial","warm","resume","restart"].includes(mode));
  const relevant=rows.filter(r=>!(previous&&["resume","restart"].includes(mode)&&
    r.key==="viewer_leave"&&r.viewer.id===previous.id&&r.viewer.source==="client_details_livestream_late_heartbeat"));
  const beat=relevant.find(r=>r.key==="viewer_heartbeat"&&r.completedAt!==null&&
    r.viewer.source.startsWith("desktop_visible:"));
  assert.ok(beat,"Completed visible desktop viewer heartbeat missing");
  const viewer=beat.viewer;
  assert.ok(relevant.every(r=>r.key==="viewer_heartbeat"&&r.viewer.id===viewer.id),
    "Unexpected viewer retirement or identity change");
  if(mode==="initial")assert.ok(previous===null&&viewer.root,"Initial viewing root missing");
  if(mode==="warm"){
    assert.ok(previous&&viewer.id===previous.id,"Warm switch replaced viewer");
    const hidden=relevant.find(r=>r.completedAt!==null&&r.viewer.source.startsWith("desktop_hidden:"));
    assert.ok(hidden&&relevant.some(r=>r.sequence>hidden.sequence&&r.completedAt!==null&&
      r.viewer.source.startsWith("desktop_visible:")),"Completed hidden/visible transition missing");
  }
  if(mode==="resume")assert.ok(previous&&viewer.id!==previous.id&&viewer.group===previous.group&&!viewer.root,
    "Resume did not create a new lease within the original viewing period");
  if(mode==="restart")assert.ok(previous&&viewer.root&&viewer.group!==previous.group,
    "Explicit restart did not create a fresh viewing period");
  return viewer;
}

export function requireViewerRetirement(rows,viewer,reason,earliest,latest) {
  assert.ok(["desktop_hidden_timeout","desktop_absolute_timeout"].includes(reason)&&
    Number.isFinite(earliest)&&Number.isFinite(latest)&&earliest<=latest);
  assert.ok(rows.every(r=>r.viewer&&r.viewer.id===viewer.id),"Unexpected viewer identity during retirement");
  const leaves=rows.filter(r=>r.key==="viewer_leave"&&r.viewer.source===reason);
  assert.ok(leaves.length===1&&leaves[0].completedAt!==null&&
    leaves[0].startedAt>=earliest&&leaves[0].startedAt<=latest,"Exact timed viewer retirement missing");
  const terminal=leaves[0];
  assert.ok(rows.every(r=>r.key==="viewer_heartbeat"?r.sequence<terminal.sequence:
    r===terminal||(r.sequence>terminal.sequence&&r.viewer.source==="client_details_livestream_late_heartbeat")),
    "Unexpected viewer request around retirement");
  return terminal;
}

export function createLiveNetworkObservation({origin,apiOrigin,clientId,now=()=>performance.now()}) {
  const pending=new Map(),latest=new Map(),first=new Map(),bodyRequests=new Map();
  const viewerJournal=[];
  let viewerOverflow=false;
  let sequence=0,watchedReceipt=null,orderWriteSeen=false;
  function keyFor(url,verb){
    if(watchedReceipt&&verb==="GET"&&url===apiOrigin+watchedReceipt.path)return "order_receipt";
    return operationKey(url,verb,apiOrigin,clientId,origin);
  }
  function observe(method,params) {
    const id=params?.requestId;
    if(typeof id!=="string"||!id)return;
    if(method==="Network.requestWillBeSent"){
      const old=pending.delete(id);
      if(old||params.redirectResponse)return;
      const verb=params.request?.method;
      try{
        const u=new URL(params.request?.url);
        if(u.origin===apiOrigin&&verb==="POST"&&
          (u.pathname==="/api/clientflow/standard-deployments/managed"||
           /^\/api\/clientflow\/release-administration\/rollback\/clients\/\d+\/orders$/.test(u.pathname)))
          orderWriteSeen=true;
      }catch{ /* not a canonical request */ }
      const key=keyFor(params.request?.url,verb);
      if(!key)return;
      if(pending.size>=256)pending.delete(pending.keys().next().value);
      const row={key,verb,sequence:++sequence,startedAt:now(),responded:false};
      // The channel is an enum, not retained request or response content.
      if(key==="ordinary_login")row.loginChannel=params.request.url===apiOrigin+"/api/auth/token"?"api":"frontend";
      if(key==="viewer_heartbeat"||key==="viewer_leave"){
        if(viewerJournal.length>=128)viewerOverflow=true;
        else{
          row.viewerEvent={key,sequence:row.sequence,startedAt:row.startedAt,
            completedAt:null,viewer:viewerRequest(key,params.request)};
          viewerJournal.push(row.viewerEvent);
        }
      }
      pending.set(id,row);
    }else if(method==="Network.requestServedFromCache"||method==="Network.loadingFailed"){
      pending.delete(id);
    }else if(method==="Network.responseReceived"){
      const row=pending.get(id);
      if(!row)return;
      if(!freshResponse(params.response)||
        keyFor(params.response.url,row.verb)!==row.key||
        (row.key==="ordinary_login"&&row.loginChannel!==
          (params.response.url===apiOrigin+"/api/auth/token"?"api":"frontend"))){
        pending.delete(id);return;
      }
      row.responded=true;
    }else if(method==="Network.loadingFinished"){
      const row=pending.get(id);
      pending.delete(id);
      if(!row?.responded)return;
      const receipt={sequence:row.sequence,startedAt:row.startedAt,completedAt:now()};
      if(row.viewerEvent)row.viewerEvent.completedAt=receipt.completedAt;
      if(!first.has(row.key)||first.get(row.key).sequence>row.sequence)first.set(row.key,receipt);
      if(!latest.has(row.key)||latest.get(row.key).sequence<row.sequence){
        latest.set(row.key,receipt);
        // Keep only a CDP locator for the three exact display projections,
        // never the body, headers, auth response or write request.
        if(["control_room","diagnostics","release_administration"].includes(row.key))
          bodyRequests.set(row.key,{requestId:id,sequence:row.sequence});
      }
    }
  }
  return {observe,mark:()=>sequence,orderWriteSeen:()=>orderWriteSeen,
    viewerRequestsSince(mark=0){
      assert.ok(!viewerOverflow&&Number.isSafeInteger(mark)&&mark>=0,"Viewer observation inventory exceeded");
      return viewerJournal.filter(row=>row.sequence>mark).map(row=>({...row,viewer:row.viewer?{...row.viewer}:null}));
    },
    watchOrderReceipt:(kind,id)=>{
      assert.ok(["update","server","local"].includes(kind)&&/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(id));
      watchedReceipt={path:kind==="update"?"/api/clientflow/standard-deployments/managed/receipts/"+id:
        "/api/clientflow/release-administration/rollback/clients/"+clientId+"/orders/"+id};
      latest.delete("order_receipt");
      for(const [request,row] of pending)if(row.key==="order_receipt")pending.delete(request);
      return sequence;
    },
    after:(key,mark=0)=>Boolean(latest.get(key)?.sequence>mark),
    first:(key)=>first.has(key)?{...first.get(key)}:null,
    latest:(key)=>latest.has(key)?{...latest.get(key)}:null,
    latestProjectionRequest:(key,mark)=>bodyRequests.get(key)?.sequence>mark?
      {...bodyRequests.get(key)}:null};
}

export function advancingVideo(first,last) {
  return Boolean(first && last && first.ready && last.ready &&
    Number.isFinite(first.time) && Number.isFinite(last.time) &&
    last.time>first.time+0.15 && first.width===last.width && first.height===last.height &&
    Number.isSafeInteger(first.presentedFrames) && first.presentedFrames>=1 &&
    Number.isSafeInteger(last.presentedFrames) && last.presentedFrames>first.presentedFrames &&
    Number.isSafeInteger(last.width) && Number.isSafeInteger(last.height) &&
    last.width>=16 && last.height>=16 && last.width*last.height<=32*1024*1024);
}

// Browser activation is not instantaneous. Bound the observed hidden
// duration on both sides rather than pretending CDP command time equals
// the actual visibility event. Exact 29/30 and 179/180 remain CI contracts.
export function hiddenDuration({hideStarted,hiddenObserved,showStarted,visibleObserved}) {
  assert.ok([hideStarted,hiddenObserved,showStarted,visibleObserved].every(Number.isFinite));
  assert.ok(hideStarted<=hiddenObserved && hiddenObserved<=showStarted && showStarted<=visibleObserved);
  return {minimum:showStarted-hiddenObserved,maximum:visibleObserved-hideStarted};
}
export async function observeShortTabSwitch({activateOther,requireHidden,activateClient,now,sleep,report=()=>{}}) {
  const hideStarted=now();
  const [,hiddenObserved]=await Promise.all([
    activateOther(),(async()=>{await requireHidden();return now();})()
  ]);
  const target=hiddenObserved+27100;
  while(now()<target)await sleep(Math.max(1,Math.ceil(target-now())));
  const showStarted=now();
  await activateClient();
  const visibleObserved=now();
  const bounds=hiddenDuration({hideStarted,hiddenObserved,showStarted,visibleObserved});
  report({...bounds,hideConfirmationMs:hiddenObserved-hideStarted,showConfirmationMs:visibleObserved-showStarted});
  assert.ok(bounds.minimum>=27000&&bounds.maximum<30000,"Short switch exceeded boundary");
  return bounds;
}

export async function waitForOrdinaryLogin({network,locationState,reload,now,sleep,origin,report=()=>{},progress=()=>{}}) {
  const end=now()+300000;
  let bootMark=null,bootEnd=null,loginReported=false;
  while(now()<end&&(bootEnd===null||now()<bootEnd)) {
    const location=await locationState();
    assert.equal(location.origin,origin,"Ordinary login left canonical origin");
    const protectedRoute=!location.hash&&((location.pathname==="/"&&!location.search)||
      (location.pathname==="/administration"&&location.search==="?section=clientflow-releases"));
    const loginObserved=network.after("ordinary_login");
    if(loginObserved&&!loginReported){loginReported=true;progress("LOGIN_POST_OBSERVED");}
    if(protectedRoute&&network.after("auth",bootMark??0)) {
      report({authenticated_read_verified:true,reloaded:bootMark!==null});
      return;
    }
    if(bootMark===null&&protectedRoute&&loginObserved) {
      bootMark=network.mark();
      bootEnd=Math.min(end,now()+30000);
      progress("AUTH_BOOT_REQUESTED");
      await reload();
    }
    await sleep(200);
  }
  throw Error("Ordinary authenticated browser observation deadline exceeded");
}

export function reportedRdpGeometry(value,clientId) {
  assert.equal(value?.client_id,clientId,"RD geometry client differs");
  const width=value.display_resolution_current_width,height=value.display_resolution_current_height;
  assert.ok(Number.isSafeInteger(width)&&Number.isSafeInteger(height)&&width>=16&&height>=16&&
    width<=8192&&height<=8192&&width*height<=32*1024*1024,"Invalid reported RD dimensions");
  return {width,height};
}
export function createRdpReadiness(expected,now=()=>performance.now()) {
  let epoch=null,firstAt=null,count=0;
  return sample=>{
    if(epoch!==null)assert.ok(sample?.connected===true&&sample.documentEpoch===epoch,
      "RD document or connection changed during readiness");
    if(!sameRdp(sample,sample)){firstAt=null;count=0;return false;}
    if(epoch===null)epoch=sample.documentEpoch;
    if(sample.width!==expected.width||sample.height!==expected.height||sample.fitReady!==true) {
      firstAt=null;count=0;return false;
    }
    if(firstAt===null)firstAt=now();
    count++;
    return count>=3&&now()-firstAt>=1500?sample:false;
  };
}
export function rdpComparison(first,last) {
  return {sample_present:Boolean(last),connected:last?.connected===true,
    same_document:Boolean(first&&last&&first.documentEpoch===last.documentEpoch),
    initial_size:first?[first.width,first.height]:null,
    observed_size:last?[last.width,last.height]:null};
}

export function expiryWindow(navigationAt,heartbeatAt) {
  assert.ok(Number.isFinite(navigationAt)&&Number.isFinite(heartbeatAt)&&
    navigationAt<=heartbeatAt&&heartbeatAt-navigationAt<=30000,
    "Viewing period start is insufficiently bounded");
  return {earliest:navigationAt+180000,latest:heartbeatAt+183000};
}

export function sameRdp(first,last) {
  return Boolean(first && last && first.connected===true && last.connected===true &&
    Number.isFinite(first.documentEpoch) && first.documentEpoch===last.documentEpoch &&
    first.width===last.width && first.height===last.height &&
    Number.isSafeInteger(last.width) && Number.isSafeInteger(last.height) &&
    last.width>=16 && last.height>=16);
}

const SHA=/^[a-f0-9]{64}$/;
const CHECKPOINT_KEYS=["schema_version","client_id","runtime_commit","epoch","session",
  "sampled_at","rd_present","rd","media","control_room_projection_verified",
  "release_administration_projection_verified","physical_qualification",
  "promotion_authorized","deployment_authorized"].sort();
const isDigest=value=>typeof value==="string"&&SHA.test(value);
export function validateCheckpoint(value,{clientId,backendCommit}) {
  assert.ok(value&&typeof value==="object"&&!Array.isArray(value));
  assert.deepEqual(Object.keys(value).sort(),CHECKPOINT_KEYS);
  assert.ok(value.schema_version===2&&value.client_id===clientId&&
    value.runtime_commit===backendCommit&&isDigest(value.epoch)&&isDigest(value.session));
  assert.ok(typeof value.sampled_at==="string"&&Number.isFinite(Date.parse(value.sampled_at)));
  assert.ok(typeof value.rd_present==="boolean"&&(value.rd===null||isDigest(value.rd)));
  assert.ok(value.rd_present||value.rd===null);
  if(value.media!==null){
    assert.ok(value.rd_present&&value.rd!==null&&value.media&&typeof value.media==="object");
    assert.deepEqual(Object.keys(value.media).sort(),["generation","sequence"]);
    assert.ok(isDigest(value.media.generation)&&Number.isSafeInteger(value.media.sequence)&&value.media.sequence>=0);
  }
  assert.ok(value.control_room_projection_verified===true&&
    value.release_administration_projection_verified===true&&
    value.physical_qualification===false&&value.promotion_authorized===false&&
    value.deployment_authorized===false);
  return value;
}
export function sameCheckpoint(first,last) {
  return first.epoch===last.epoch && first.session===last.session &&
    first.runtime_commit===last.runtime_commit && first.client_id===last.client_id &&
    Date.parse(first.sampled_at)<Date.parse(last.sampled_at);
}
export function verifyServerCorrelation(baseline,first,last,final,expected) {
  for(const item of [baseline,first,last,final])validateCheckpoint(item,expected);
  assert.ok(sameCheckpoint(baseline,first)&&sameCheckpoint(first,last)&&sameCheckpoint(last,final),
    "Installation or ordinary login context changed");
  assert.ok(!baseline.rd_present&&baseline.rd===null&&
    first.rd_present&&last.rd_present&&final.rd_present&&
    first.rd!==null&&first.rd===last.rd&&first.rd===final.rd,
    "Ordinary native RD relay identity changed");
  assert.ok(first.media && last.media && first.media.generation===last.media.generation &&
    first.media.sequence<last.media.sequence,"No actual HLS publication advance during ordinary RD");
  return true;
}
export function liveReport({clientId,commit,backendCommit,observations,checkpoints}) {
  const required=["release_administration","rd_connection","livestream_initial_playback",
    "short_real_tab_switch","hidden_timeout_and_resume","absolute_timeout_and_restart",
    "rd_connection_preserved","control_room_system","control_room_network",
    "control_room_configuration","control_room_diagnostics"];
  assert.ok(Number.isSafeInteger(clientId)&&clientId>0);
  assert.match(commit,/^[a-f0-9]{40}$/);
  assert.deepEqual(Object.keys(observations).sort(),required.slice().sort());
  assert.ok(required.every(key=>observations[key]===true));
  assert.match(backendCommit,/^[a-f0-9]{40}$/);
  assert.ok(Array.isArray(checkpoints)&&checkpoints.length===4);
  verifyServerCorrelation(...checkpoints,{clientId,backendCommit});
  return {schema_version:2,scope:"live_authenticated_operator_browser_observation",
    client_id:clientId,frontend_commit:commit,backend_commit:backendCommit,observations,
    server_installation_binding_verified:true,server_rd_hls_correlation_verified:true,
    trusted_browser_receipt_verified:false,physical_qualification:false,
    human_attestation_created:false,promotion_authorized:false,deployment_authorized:false};
}
