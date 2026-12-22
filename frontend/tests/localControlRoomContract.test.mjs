import test from "node:test";
import assert from "node:assert/strict";
import {sample} from "./fixtures/machineBrowserFixture.mjs";
import {localControlOrigin,validateLocalControlProjection,verifyLocalControlPair,readLocalControlProjection,readLocalControlRefresh,LocalControlPending} from "../src/qualification/localControlRoomContract.mjs";
import {validateReadProjection} from "../src/qualification/machineBrowserReadContract.mjs";

const loc=new URL("http://localhost:12345/qualification-control-room.html");
function local(sequence=1){
  const value=sample(sequence);
  return {schema_version:2,scope:value.scope,sequence,sampled_at:value.sampled_at,control:value.projection.control,
    media:{generation_id:"fixture-generation",generation_state:"running",generation_current:true,agent_fresh:true,
      media_recent:true,producer_state:"running",sequence,last_manifest_at:value.sampled_at,
      last_upload_at:value.sampled_at,agent_reported_at:value.sampled_at},
    private_fields:{active_network_type:"LAN",active_network_ip:"192.0.2.10",active_network_interface:"eth0",kiosk_url:"https://example.invalid/kiosk"},
    browser_qualification:false,physical_qualification:false,deployment_authorized:false,promotion_authorized:false};
}
test("private local read has exact scope and does not widen hosted public projection",()=>{
  assert.ok(localControlOrigin(loc));
  for(const url of ["https://display.planiq.dk/qualification-control-room.html","http://localhost:12345/other",
    "http://localhost:12345/qualification-control-room.html?x=1","http://localhost:12345/qualification-control-room.html#x",
    "http://127.0.0.1:12345/qualification-control-room.html"]){
    assert.equal(localControlOrigin(new URL(url)),false);
  }
  assert.equal(validateLocalControlProjection(local(),1).private_fields.active_network_ip,"192.0.2.10");
  const hosted=sample();hosted.projection.control.active_network_ip="192.0.2.10";
  assert.throws(()=>validateReadProjection(hosted,1));
  for(const mutate of [v=>v.control.client_id=4,v=>v.scope.epoch="bad",v=>v.private_fields.password="synthetic",
    v=>v.private_fields.kiosk_url="",v=>v.private_fields.active_network_ip="x".repeat(256),v=>v.physical_qualification=true,
    v=>v.control.diagnostics.updated_at="2026-12-13T00:00:00Z"]){
    const value=local();mutate(value);assert.throws(()=>validateLocalControlProjection(value,1));
  }
});
test("local timer refresh requires same exact scope and advancing durable measured telemetry",()=>{
  assert.ok(verifyLocalControlPair(local(1),local(2)));
  for(const mutate of [v=>v.scope.epoch="d".repeat(64),v=>v.scope.runtime_commit="d".repeat(40),
    v=>v.sampled_at="2026-12-12T12:00:16Z",v=>v.control.presence.status.status_reported_at=local().control.presence.status.status_reported_at,
    v=>v.control.diagnostics.updated_at=local().control.diagnostics.updated_at,v=>v.control.diagnostics.client_time_utc=local().control.diagnostics.client_time_utc]){
    const value=local(2);mutate(value);assert.throws(()=>verifyLocalControlPair(local(),value));
  }
});
test("local reads are bounded, credential-free, same-origin and deny extra or foreign data",async()=>{
  const address=loc.origin+"/control-projection.json";
  function reply(value,status=200,url=address,type="application/json"){
    const response=new Response(JSON.stringify(value),{status,headers:{"content-type":type}});
    Object.defineProperty(response,"url",{value:url});return response;
  }
  assert.equal((await readLocalControlProjection(1,{locationRef:loc,transport:async(url,options)=>{
    assert.equal(url,address);assert.equal(options.method,"GET");assert.equal(options.credentials,"omit");
    assert.equal(options.redirect,"error");assert.equal(options.mode,"same-origin");
    assert.equal(options.headers.Authorization,undefined);return reply(local());
  }})).sequence,1);
  for(const response of [reply(local(),403),reply(local(),200,"http://other.example/control-projection.json"),
    reply(local(),200,address,"text/html"),reply({...local(),extra:"x".repeat(17000)})]){
    await assert.rejects(readLocalControlProjection(1,{locationRef:loc,transport:async()=>response}));
  }
  let called=false;
  await assert.rejects(readLocalControlProjection(1,{locationRef:new URL("https://display.planiq.dk/qualification-control-room.html"),
    transport:async()=>{called=true;return reply(local());}}));
  assert.equal(called,false);
});


test("automatic refresh waits only for bounded pending measured data, never for auth or invalid data",async()=>{
  let reads=0,waits=0;
  const result=await readLocalControlRefresh({read:async(sequence,{signal})=>{
    assert.equal(sequence,2);assert.ok(signal instanceof AbortSignal);
    if(++reads<3)throw new LocalControlPending();
    return local(2);
  },wait:async(ms)=>{assert.equal(ms,5000);waits++;}});
  assert.equal(result.sequence,2);assert.equal(reads,3);assert.equal(waits,2);
  reads=0;waits=0;
  await assert.rejects(readLocalControlRefresh({read:async()=>{reads++;throw new Error("Denied");},
    wait:async()=>{waits++;}}),/Denied/);
  assert.equal(reads,1);assert.equal(waits,0);
  reads=0;waits=0;
  await assert.rejects(readLocalControlRefresh({read:async()=>{reads++;throw new LocalControlPending();},
    wait:async()=>{waits++;}}),LocalControlPending);
  assert.equal(reads,16);assert.equal(waits,15);
});


test("local media evidence requires fresh running publication and the same advancing generation",()=>{
  for(const change of [{media_recent:false},{producer_state:"stopped"},{generation_current:false},
    {last_manifest_at:"2026-12-12T11:00:00Z"}]){
    const value=local();Object.assign(value.media,change);
    assert.throws(()=>validateLocalControlProjection(value,1));
  }
  for(const change of [{generation_id:"foreign"},{sequence:1}]){
    const value=local(2);Object.assign(value.media,change);
    assert.throws(()=>verifyLocalControlPair(local(1),value));
  }
});

test("ordinary System values and local exact update values preserve zero, measured counts and time",async()=>{
  const {operationalSystemRows,localSystemUpdateValues,formatDateTime,installedClientflowVersion,
    updateCountValue}=await import("../src/utils/controlRoomReadValues.mjs");
  const first=local(1),last=local(2);
  first.control.ubuntu_update_inventory.update_count=0;
  Object.assign(first.control.firmware,{update_count:0,update_available:false});
  last.control.ubuntu_update_inventory.update_count=3;
  Object.assign(last.control.firmware,{update_count:1,update_available:true});
  validateLocalControlProjection(first,1);validateLocalControlProjection(last,2);
  const rows=operationalSystemRows({client:first.control,clientOnline:true,uptime:"120"});
  assert.deepEqual(rows.map(({proofKey,value})=>[proofKey,value]),[
    ["system_connection","Online"],["system_uptime","2 min. 0 sek."],
    ["system_last_seen",formatDateTime(first.control.presence.status.reported_at,true)]]);
  const later=operationalSystemRows({client:last.control,clientOnline:true,uptime:"240"});
  assert.notEqual(rows[1].value,later[1].value);
  assert.notEqual(rows[2].value,later[2].value);
  assert.equal(operationalSystemRows({clientOnline:false})[0].value,"Offline");
  assert.equal(operationalSystemRows({clientOnline:null})[0].value,"Ukendt");
  const values=sample=>localSystemUpdateValues(sample.control);
  assert.deepEqual(values(first).map(row=>[row.installed,row.target]),[
    [first.control.client_version,undefined],[first.control.ubuntu_version,0],[undefined,0]]);
  assert.deepEqual(values(last).map(row=>row.target),[undefined,3,1]);
  assert.equal(installedClientflowVersion("v1.4.20"),"1.4.20");
  assert.equal(updateCountValue(null),"Ukendt");
  assert.equal(updateCountValue(0),0);
});

test("versioned DOM observer reports only five exact domain booleans and rejects a wrong value in each domain",async()=>{
  const {observe,observeDomains}=await import("../src/qualification/localControlRoomDomObservation.mjs");
  const {restrictedControlRows,localMediaDiagnosticRows,formatDiagnosticValue,operationalSystemRows,
    localSystemUpdateValues,networkConnectionLabel}=await import("../src/utils/controlRoomReadValues.mjs");
  const value=local(1),control=value.control,fields=new Map();
  const node=(text,extra={})=>({innerText:String(text),getClientRects:()=>[{}],...extra});
  const put=(key,text,extra)=>fields.set(key,node(text,extra));
  const root=node("",{dataset:{phase:"observed",sequence:"1"},contains:e=>[...fields.values()].includes(e)});
  fields.set("local-control-surface",root);
  for(const row of operationalSystemRows({client:control,clientOnline:true,uptime:control.diagnostics.uptime}))
    put("local-control-"+row.proofKey,row.value);
  for(const row of localSystemUpdateValues(control)){
    if(row.installedProofKey)put("local-control-"+row.installedProofKey,row.installed);
    if(row.targetProofKey)put("local-control-"+row.targetProofKey,row.target);
  }
  for(const row of [...restrictedControlRows(control),...localMediaDiagnosticRows(value.media)])
    put("machine-"+row.proofKey,formatDiagnosticValue(row.value,row.fallback||"ukendt"),{dataset:{level:row.level||"neutral"}});
  put("machine-local_connection_heading",networkConnectionLabel(control,true));
  for(const key of ["active_network_type","active_network_ip","active_network_interface"])
    put("local-control-"+key,value.private_fields[key]);
  put("local-control-kiosk_url","",{tagName:"INPUT",disabled:true,value:value.private_fields.kiosk_url});
  put("machine-refresh_interval","",{tagName:"INPUT",disabled:true,value:String(control.browser_refresh_interval_sec)});
  const prior={document:globalThis.document,location:globalThis.location,getComputedStyle:globalThis.getComputedStyle};
  Object.assign(globalThis,{location:loc,document:{visibilityState:"visible",querySelectorAll:selector=>{
    const key=/^\[data-testid="([^"]+)"\]$/.exec(selector)?.[1];
    return fields.has(key)?[fields.get(key)]:[];
  }},getComputedStyle:()=>({display:"block",visibility:"visible",opacity:"1"})});
  try{
    const good={system:true,network:true,configuration:true,diagnostics:true,update_inventory:true};
    assert.deepEqual(observeDomains(value,loc.href),good);
    assert.equal(observe(value,loc.href),true);
    for(const [domain,key,property] of [
      ["system","local-control-system_uptime","innerText"],
      ["network","machine-local_connection_heading","innerText"],
      ["network","local-control-active_network_ip","innerText"],
      ["configuration","local-control-kiosk_url","value"],
      ["diagnostics","machine-client_time_utc","innerText"],
      ["update_inventory","local-control-system_ubuntu_count","innerText"],
    ]){
      const element=fields.get(key),before=element[property];
      element[property]="wrong";
      assert.deepEqual(observeDomains(value,loc.href),{...good,[domain]:false});
      assert.equal(observe(value,loc.href),false);
      element[property]=before;
    }
    globalThis.document.visibilityState="hidden";
    assert.equal(observeDomains(value,loc.href),null);
    assert.equal(observe(value,loc.href),false);
  }finally{Object.assign(globalThis,prior);}
});
