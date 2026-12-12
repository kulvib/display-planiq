/** Run the real release UI in isolated Chromium, without production credentials.
 * Only loopback synthetic API calls are allowed. Not a physical test or a
 * source of release authorization. No additional npm dependency is required.
 */
import assert from "node:assert/strict";
import {spawn,spawnSync} from "node:child_process";
import {mkdtemp,readFile,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join,resolve} from "node:path";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";
import {build,preview} from "vite";
import react from "@vitejs/plugin-react";

const root=resolve(fileURLToPath(new URL("..",import.meta.url)));
const base="/api/clientflow/release-administration";
const policy={target_release_id:"clientflow-9.8.7-seq-9007",target_version:"9.8.7",
  source_version:"9.8.6",source_versions:["9.8.6"],revision:7,max_clients:25,max_concurrent:4,
  review_available:true,rollback_available:false};
const stable="clientflow-9.8.6-seq-9006";
const later="2026-01-02T10:00:00Z",earlier="2026-01-02T09:00:00Z";
const clients=[
  {id:9001,name:"Synthetic Alpha",organization_id:31,organization_name:"Synthetic A",reported_version:"9.8.6"},
  {id:9002,name:"Synthetic Beta",organization_id:32,organization_name:"Synthetic B",reported_version:"9.8.6"},
  {id:9003,name:"Synthetic Current",organization_id:31,organization_name:"Synthetic A",reported_version:"9.8.7"},
];
const fleetClients=Array.from({length:100},(_,i)=>({
  id:9100+i,name:"Fleet "+String(i+1).padStart(3,"0"),
  organization_id:41+Math.floor(i/25),organization_name:"Fleet Org "+(1+Math.floor(i/25)),
  reported_version:"9.8.6",
}));
const snapshot={
  managed_catalog:true,phase:"standard_baseline",stable_release_id:stable,stable_version:"9.8.6",
  revision:7,receipt_actor_id:808,cutover_enabled:false,fleet_open:false,authorization_active:false,
  standard_order_review_available:false,successor_pilot_review_available:false,rollback_available:false,
  fresh_install_open:false,closed_standard_transition_pending:false,client_inventory_complete:true,
  available_clients:clients,available_releases:[{release_id:stable,version:"9.8.6",status:"stable",deployment_authorized:false}],
  waves:[],managed_rollout:policy,active_deployments_complete:true,active_deployments:[],
  pending_recoveries_complete:true,pending_recoveries:[],pending_rollbacks_complete:true,pending_rollbacks:[],
  rollback_queue:{complete:true,rollback_authorized:false,delivery_enabled:false,observed_at:1770000000,entries:[]},
  rollback_execution_capacity:{complete:true,rollback_authorized:false,limit:4,occupied:0},
  recent_rollbacks_verified:true,
  recent_rollbacks:[{operation_id:"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",client_id:9003,client_name:"Synthetic Current",
    source_release_id:policy.target_release_id,target_release_id:stable,installation_source:"local",state:"succeeded",
    observed_release_id:stable,completed_at:earlier}],
  recent_deployments:[{id:"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",client_id:9003,client_name:"Synthetic Current",
    target_release_id:policy.target_release_id,target_version:"9.8.7",state:"succeeded",
    requested_at:earlier,state_updated_at:later,completed_at:later,observed_release_id:policy.target_release_id}],
};
const inventoryPath=base+"/rollback/clients/9003/inventory";
const surveyIds=new Set(),unexpected=[];
const updateOrders=new Map(),rollbackOrders=new Map(),usedSurveys=new Set();
let updateReads=0,rollbackReads=0;
const controlRoomReads=new Set();
const UUID=/^[a-f0-9]{8}-[a-f0-9]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[a-f0-9]{12}$/;
const orderPath="/api/clientflow/standard-deployments/managed";
const rollbackPath=base+"/rollback/clients/9003/orders";
let state="open",generation=1,reviewCount=0,snapshotCount=0;
function inventory(survey_id){
  const version=(v,seq,server_status,local_reported,preferred_source,order_available)=>({
    release_id:"clientflow-"+v+"-seq-"+seq,version:v,release_sequence:seq,server_status,local_reported,
    preferred_source,order_available,rollback_authorized:false,local_payload_verified:false});
  return {client_id:9003,survey_id,rollback_authorized:false,state:"succeeded",
    source:{target_release_id:policy.target_release_id,target_version:"9.8.7",target_release_sequence:9007,bundle_sha256:"a".repeat(64)},
    highest_release_sequence:9007,inventory_sha256:"b".repeat(64),observed_at:later,
    versions:[version("9.8.6",9006,"verified",true,"server",true),
      version("9.8.5",9005,"not_retained",true,"local",true),
      version("9.8.4",9004,"unverified",true,null,false)]};
}
function send(res,body,status=200){
  if(res.destroyed||res.writableEnded)return;
  res.writeHead(status,{"Content-Type":"application/json","Cache-Control":"no-store"});
  res.end(JSON.stringify(body));
}
async function readJson(req){
  let raw="";
  for await(const chunk of req){raw+=chunk;if(raw.length>2048)throw Error("Fixture request too large");}
  return JSON.parse(raw);
}
const fixture={
  name:"isolated-release-qualification-fixtures",
  configurePreviewServer(server){
    server.middlewares.use((req,res,next)=>{
      const url=new URL(req.url,"http://127.0.0.1");
      const p=url.pathname,m=req.method;
      if(!p.startsWith("/api/")&&!p.startsWith("/__qualification/"))return next();
      void (async()=>{
        if(m==="POST"&&["/__qualification/transition/closed","/__qualification/transition/invalid",
          "/__qualification/transition/fleet","/__qualification/transition/fleet_reduced"].includes(p)){
          state=p.split("/").at(-1);generation++;return send(res,{ok:true});
        }
        if(m==="POST"&&p==="/api/clients/release-administration-realtime/capability")
          return send(res,{capability:"synthetic-realtime-only",generation});
        if(m==="GET"&&p==="/api/clients/control-room-realtime/wait"){
          await delay(350);
          return send(res,{generation,changed:Number(url.searchParams.get("after"))!==generation});
        }
        if(m==="GET"&&p===base){
          snapshotCount++;
          const body=structuredClone(snapshot);
          if(state==="fleet"||state==="fleet_reduced"){
            body.available_clients=structuredClone(fleetClients);
            body.managed_rollout.max_clients=state==="fleet"?100:25;
          }else if(state!=="open")body.managed_rollout.review_available=false;
          if(state==="invalid")body.client_inventory_complete=false;
          return send(res,body);
        }
        if(m==="GET"&&p==="/api/clientflow/standard-deployments/managed/availability"&&
            ["open","fleet","fleet_reduced"].includes(state)){
          reviewCount++;return send(res,{...policy,
            max_clients:state==="fleet"?100:25,available:true,bundle_sha256:"a".repeat(64)});
        }
        // Synthetic-only order endpoints. Reject every unexpected scope,
        // duplicate, password, revision, or target. The deliberately mismatched
        // response simulates an ambiguous acknowledgement after a commit.
        if(m==="POST"&&p===orderPath){
          const body=await readJson(req);
          assert.deepEqual(Object.keys(body).sort(),["confirmed","expected_bundle_sha256","expected_revision",
            "organization_scope","password","request_id","target_release_id","targets"].sort());
          assert.equal(state,"open");
          assert.equal(updateOrders.size,0);
          assert.ok(UUID.test(body.request_id));
          assert.equal(body.confirmed,true);
          assert.equal(body.password,"synthetic-test-only");
          assert.equal(body.target_release_id,policy.target_release_id);
          assert.equal(body.expected_bundle_sha256,"a".repeat(64));
          assert.equal(body.expected_revision,7);
          assert.deepEqual(body.organization_scope,{kind:"organization",organization_id:31});
          assert.deepEqual(body.targets,[{client_id:9001,expected_source_version:"9.8.6",expected_organization_id:31}]);
          const receipt={request_id:body.request_id,target_release_id:policy.target_release_id,
            deployments:[{client_id:9001,state:"authorized",deployment_id:"cccccccc-cccc-4ccc-8ccc-cccccccccccc"}]};
          updateOrders.set(body.request_id,receipt);
          return send(res,{...receipt,request_id:"dddddddd-dddd-4ddd-8ddd-dddddddddddd"});
        }
        if(m==="GET"&&p.startsWith(orderPath+"/receipts/")&&updateOrders.has(p.split("/").at(-1))){
          updateReads++;return send(res,updateOrders.get(p.split("/").at(-1)));
        }
        if(m==="POST"&&p===rollbackPath){
          const body=await readJson(req);
          assert.deepEqual(Object.keys(body).sort(),["request_id","survey_id","source_id","target_id",
            "expected_organization_id","expected_revision","reason","password","confirmed"].sort());
          assert.ok(UUID.test(body.request_id)&&surveyIds.has(body.survey_id)&&!usedSurveys.has(body.survey_id));
          assert.ok(!rollbackOrders.has(body.request_id)&&rollbackOrders.size<2);
          assert.equal(body.confirmed,true);assert.equal(body.password,"synthetic-test-only");
          assert.equal(body.reason,"synthetic rollback");assert.equal(body.expected_organization_id,31);
          assert.equal(body.expected_revision,7);assert.equal(body.source_id,policy.target_release_id);
          const local=rollbackOrders.size===0;
          const targetId=local?"clientflow-9.8.5-seq-9005":stable;
          assert.equal(body.target_id,targetId);
          const receipt={rollback_authorized:false,state:"requested",cancellation:null,request_sha256:"d".repeat(64),
            request:{schema_version:2,actor_user_id:808,operation_id:body.request_id,client_id:9003,
              survey_id:body.survey_id,control_revision:7,organization_id:31,rollback_authorized:false,
              installation_source:local?"local":"server",
              source:inventory(body.survey_id).source,
              target:{target_release_id:targetId,target_version:local?"9.8.5":"9.8.6",
                target_release_sequence:local?9005:9006,bundle_sha256:"e".repeat(64)}}};
          usedSurveys.add(body.survey_id);rollbackOrders.set(body.request_id,receipt);
          return send(res,{...receipt,request:{...receipt.request,actor_user_id:809}});
        }
        if(m==="GET"&&p.startsWith(rollbackPath+"/")&&rollbackOrders.has(p.split("/").at(-1))){
          rollbackReads++;return send(res,rollbackOrders.get(p.split("/").at(-1)));
        }
        if(m==="POST"&&p===inventoryPath){
          const body=await readJson(req);
          if(Object.keys(body).length!==1||!(/^[a-f0-9-]{36}$/).test(body.survey_id||""))throw Error("Invalid survey");
          surveyIds.add(body.survey_id);
          return send(res,{client_id:9003,survey_id:body.survey_id,rollback_authorized:false});
        }
        if(m==="GET"&&p.startsWith(inventoryPath+"/")&&surveyIds.has(p.slice(inventoryPath.length+1)))
          return send(res,inventory(p.slice(inventoryPath.length+1)));
        // Only these exact read-only synthetic Control Room endpoints are
        // permitted. No production auth, configuration or system command.
        if(m==="GET"){
          const reads={
            "/api/auth/me":{id:808,username:"synthetic-superadmin",role:"superadmin",organization_id:null},
            "/api/clientflow/releases":{latest_stable:"9.8.6",releases:[]},
            "/api/clients/9003/clientflow-recovery-gate":{blocked:false},
            "/api/clientflow/standard-deployments/managed/clients/9003/preview":
              {available:false,rollback_available:false,reason_code:"policy_closed"},
            "/api/organizations/":[{id:31,name:"Synthetic A"}],
            "/api/clients/9003/livestream-diagnostics":{
              client_id:9003,generation_current:true,media_recent:true,agent_fresh:true,
              generation_state:"running",producer_state:"running"},
          };
          if(Object.hasOwn(reads,p)){
            controlRoomReads.add(p);
            return send(res,reads[p]);
          }
        }
        unexpected.push(m+" "+p);
        return send(res,{detail:"Fixture endpoint not allowed"},403);
      })().catch(()=>{unexpected.push("invalid fixture request");send(res,{detail:"Fixture refused"},400);});
    });
  },
};
const expected=[
  "ordinary_two_actions_and_status","wide_narrow_responsive_layout","organization_search_and_single_target",
  "exact_review_and_password_gate","update_exact_order_and_receipt_recovery","rendered_update_and_rollback_history",
  "fleet_100_selection_and_live_cap_reduction","realtime_closed_policy_blocks_order",
  "invalid_snapshot_fail_closed","rendered_server_first_local_only_and_unverified_rollback",
  "rollback_live_status_invalidates_review","rollback_local_exact_order_and_receipt_recovery",
  "rollback_server_exact_order_and_receipt_recovery",
  "livestream_fullscreen_native_zoom_fit_scroll_same_video",
  "desktop_hook_short_visibility_keeps_viewer",
  "desktop_hook_hidden_timeout_preserves_absolute_period",
  "desktop_hook_absolute_expiry_frozen_frame_explicit_restart",
  "control_room_system_updates_current_and_stale_fail_closed",
  "control_room_network_projection_updates_without_remount",
  "control_room_configuration_draft_and_current_projection",
  "control_room_diagnostics_generation_bound_read",
  "control_room_display_sleep_wake_buttons_pending_and_confirmed",
];
function chrome(){
  for(const name of ["google-chrome","google-chrome-stable","chromium","chromium-browser"]){
    if(spawnSync(name,["--version"],{stdio:"ignore",timeout:5000}).status===0)return name;
  }
  throw Error("Real Chromium/Chrome is required");
}
async function until(fn,timeout,label){
  const deadline=Date.now()+timeout;
  do{
    const result=await fn();
    if(result)return result;
    await delay(100);
  }while(Date.now()<deadline);
  throw Error(label);
}
async function openCDP(port){
  const target=await until(async()=>{
    try{return (await (await fetch("http://127.0.0.1:"+port+"/json/list",{signal:AbortSignal.timeout(2000)})).json()).find(x=>x.type==="page");}
    catch{return null;}
  },15000,"Chrome page missing");
  const socket=new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((ok,no)=>{
    const timer=setTimeout(()=>no(Error("Chrome debugger timeout")),10000);
    socket.addEventListener("open",()=>{clearTimeout(timer);ok();},{once:true});
    socket.addEventListener("error",()=>{clearTimeout(timer);no(Error("Chrome debugger failed"));},{once:true});
  });
  let id=0;
  const pending=new Map(),errors=[],diagnostics=[];
  const note=value=>{if(diagnostics.length<40)diagnostics.push(String(value).slice(0,500));};
  socket.addEventListener("message",event=>{
    const value=JSON.parse(event.data);
    if(value.method==="Runtime.consoleAPICalled"&&value.params?.type==="error"){
      errors.push("console error");
      note(value.params.args.map(x=>x.description||x.value||x.type).join(" "));
    }
    if(value.method==="Runtime.exceptionThrown"){
      errors.push("runtime exception");
      note(value.params.exceptionDetails?.exception?.description||value.params.exceptionDetails?.text);
    }
    if(value.method==="Log.entryAdded"&&value.params?.entry?.level==="error")
      note(value.params.entry.text);
    if(value.method==="Network.loadingFailed"&&!value.params?.canceled)
      note("Network.loadingFailed: "+value.params.errorText);
    if(value.method==="Network.responseReceived"&&value.params?.response?.status>=400)
      note("HTTP "+value.params.response.status+" "+value.params.response.url);
    if(pending.has(value.id)){
      const resolve=pending.get(value.id);pending.delete(value.id);resolve(value);
    }
  });
  async function send(method,params={}){
    const key=++id;
    const value=await new Promise((ok,no)=>{
      const timer=setTimeout(()=>{pending.delete(key);no(Error("Chrome protocol timeout"));},10000);
      pending.set(key,data=>{clearTimeout(timer);ok(data);});
      socket.send(JSON.stringify({id:key,method,params}));
    });
    if(value.error)throw Error("Chrome protocol error");
    return value.result;
  }
  return {socket,send,errors,diagnostics};
}
let server,browser,profile,cdp,output;
let lastPage=null;
try{
  // Never reuse a configured external origin or authenticated browser profile.
  process.env.VITE_API_URL="";
  process.env.VITE_WS_API_URL="";
  // Compile the fixture separately from dist. No dev-server optimizer, HMR,
  // or dependency reload can race the browser qualification.
  output=await mkdtemp(join(tmpdir(),"planiq-release-browser-build-"));
  const buildOptions={outDir:output,emptyOutDir:true,rollupOptions:{input:join(root,"tests/browser/releaseQualification.html")}};
  await build({root,configFile:false,plugins:[react()],publicDir:false,build:buildOptions});
  server=await preview({root,configFile:false,plugins:[fixture],publicDir:false,
    build:{outDir:output},preview:{host:"127.0.0.1",port:0,strictPort:true}});
  const port=server.httpServer.address().port;
  const url="http://127.0.0.1:"+port+"/tests/browser/releaseQualification.html";
  const entry=await fetch(url,{signal:AbortSignal.timeout(5000)});
  assert.ok(entry.ok&& (await entry.text()).includes('id="result"'),"Compiled fixture not served");
  profile=await mkdtemp(join(tmpdir(),"planiq-release-chrome-"));
  const args=["--headless=new","--disable-dev-shm-usage","--disable-background-networking",
    "--no-first-run","--no-default-browser-check","--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
    "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0","--window-size=1440,1000",
    "--user-data-dir="+profile,"about:blank"];
  // The hosted CI job is an isolated disposable test environment; never
  // disable the sandbox on a normal local/operator browser.
  if(process.env.GITHUB_ACTIONS==="true")args.unshift("--no-sandbox");
  browser=spawn(chrome(),args,{stdio:"ignore"});
  browser.on("error",()=>{});
  const debugPort=await until(async()=>{
    if(browser.exitCode!==null)throw Error("Chrome exited before debugger startup");
    try{return Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0])||null;}
    catch{return null;}
  },20000,"Chrome debugger not available");
  cdp=await openCDP(debugPort);
  await cdp.send("Runtime.enable");
  await cdp.send("Page.enable");
  await cdp.send("Log.enable");
  await cdp.send("Network.enable");
  const navigation=await cdp.send("Page.navigate",{url});
  assert.ok(!navigation.errorText,navigation.errorText||"Browser navigation failed");
  let requestedZoomFullscreen=false;
  const result=await until(async()=>{
    const evaluated=await cdp.send("Runtime.evaluate",{expression:
      '(()=>{const e=document.getElementById("result");return {url:location.href,ready:document.readyState,state:e?.dataset.state||"missing",stage:e?.dataset.stage||"",result:e?.textContent||"",text:document.getElementById("root")?.innerText?.slice(0,1800)||"",controls:[...document.querySelectorAll("[aria-expanded],input,button,[role=combobox]")].slice(0,45).map(x=>({tag:x.tagName,id:x.id,role:x.getAttribute("role"),label:x.getAttribute("aria-label"),labelledBy:x.getAttribute("aria-labelledby"),controls:x.getAttribute("aria-controls"),expanded:x.getAttribute("aria-expanded"),disabled:x.disabled===true,text:x.tagName==="INPUT"?"":(x.innerText||"").slice(0,120)}))}})()',
      returnByValue:true});
    lastPage=evaluated?.result?.value||lastPage;
    if(lastPage?.stage==="livestream_zoom_fullscreen_ready"&&!requestedZoomFullscreen){
      requestedZoomFullscreen=true;
      // Exercise the same fullscreen helper as the real pages using a trusted
      // pointer event, not an injected Promise or synthetic fullscreen state.
      const evaluated=await cdp.send("Runtime.evaluate",{
        expression:'(()=>{const el=document.getElementById("zoom-enter-fullscreen");if(!el)return null;el.scrollIntoView({block:"center"});const r=el.getBoundingClientRect();const x=r.left+r.width/2,y=r.top+r.height/2;return document.elementFromPoint(x,y)===el?{x,y}:null;})()',
        returnByValue:true});
      const point=evaluated?.result?.value;
      assert.ok(point&&Number.isFinite(point.x)&&Number.isFinite(point.y),"Actual fullscreen trigger missing");
      await cdp.send("Input.dispatchMouseEvent",{type:"mouseMoved",x:point.x,y:point.y});
      await cdp.send("Input.dispatchMouseEvent",{type:"mousePressed",x:point.x,y:point.y,button:"left",buttons:1,clickCount:1});
      await cdp.send("Input.dispatchMouseEvent",{type:"mouseReleased",x:point.x,y:point.y,button:"left",buttons:0,clickCount:1});
      // The fixture independently requires document.fullscreenElement, toolbar,
      // exact geometry, reachable overflow and unchanged video identity.
    }
    if(lastPage?.state==="passed"||lastPage?.state==="failed")return lastPage.result;
    if(cdp.errors.length)throw Error("Browser exception before completion");
    return null;
  },100000,"Browser qualification result missing");
  const report=JSON.parse(result);
  assert.equal(report.error,undefined,report.error);
  assert.deepEqual(report.checks,expected);
  assert.equal(report.scope,"isolated_synthetic_browser");
  assert.equal(report.physical_acceptance,false);
  assert.deepEqual(unexpected,[],"Unexpected API call (all external and non-fixture mutations are denied)");
  assert.deepEqual(cdp.errors,[],"Browser runtime/console error");
  assert.equal(reviewCount,3);
  assert.equal(updateOrders.size,1);
  assert.equal(updateReads,1);
  assert.equal(rollbackOrders.size,2);
  assert.equal(rollbackReads,2);
  assert.equal(usedSurveys.size,2);
  assert.deepEqual([...controlRoomReads].sort(),[
    "/api/auth/me","/api/clientflow/releases","/api/clients/9003/clientflow-recovery-gate",
    "/api/clientflow/standard-deployments/managed/clients/9003/preview",
    "/api/organizations/","/api/clients/9003/livestream-diagnostics",
  ].sort(),"Control Room fixture did not exercise the exact read routes");
  assert.ok(surveyIds.size>=3&&surveyIds.size<=5,"Unexpected rollback inventory reuse or polling");
  assert.ok(snapshotCount>=3,"Realtime status was not refetched");
  console.log(JSON.stringify({...report,unexpected_api_calls:0,review_count:reviewCount,release_snapshot_count:snapshotCount,
    synthetic_update_orders:updateOrders.size,synthetic_rollback_orders:rollbackOrders.size,
    update_receipt_reads:updateReads,rollback_receipt_reads:rollbackReads}));
  console.log("RENDERED_RELEASE_BROWSER_QUALIFICATION=PASS");
}catch(error){
  // Only the isolated synthetic page and its bounded diagnostics are logged.
  console.error(JSON.stringify({message:error.message,lastPage,diagnostics:cdp?.diagnostics||[],unexpected,reviewCount,snapshotCount}));
  throw error;
}finally{
  cdp?.socket.close();
  if(browser&&browser.exitCode===null){
    browser.kill("SIGTERM");
    await delay(500);
    if(browser.exitCode===null)browser.kill("SIGKILL");
  }
  if(server)await new Promise(resolve=>server.httpServer.close(resolve));
  if(output)await rm(output,{recursive:true,force:true});
  if(profile)await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200});
}
