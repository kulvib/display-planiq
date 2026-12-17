import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import {parseLiveArguments,exactApiRead,advancingVideo,sameRdp,liveReport,validateCheckpoint,verifyServerCorrelation,createLiveNetworkObservation,hiddenDuration,shortTabSwitchWithinBounds,SHORT_REAL_TAB_SWITCH_TARGET_MS,expiryWindow,createReleaseWriteGuard,requireViewerHeartbeat,requireViewerRetirement,liveOperatorEvidenceUrl,TRUSTED_RECEIPT_FETCH_MS,TRUSTED_RECEIPT_CDP_MS,fetchTrustedBrowserReceipt,trustedReceiptOutcome,requireTrustedHistoryAdmission,checkpointResponsePending,checkpointReady,requireLiveOperatorDeployment,liveOperatorChromeEnvironment,verifyLiveOperatorPreflight}
  from "../scripts/liveOperatorQualificationContract.mjs";
const args=["--origin","https://display.example","--api-origin","https://api.example",
  "--client","3","--commit","a".repeat(40),"--backend-commit","b".repeat(40),"--chrome","/usr/bin/chromium"];
test("live runner requires explicit exact origins, client, commit and executable",()=>{
  assert.equal(parseLiveArguments(args).clientId,3);
  for(const [index,value] of [[1,"http://display.example"],[1,"https://user@display.example"],
    [1,"https://display.example/other"],[3,"https://api.example?x=y"],[5,"0"],
    [7,"a".repeat(12)],[9,"b".repeat(12)],[11,"chrome"]]){
    const bad=[...args];bad[index]=value;assert.throws(()=>parseLiveArguments(bad));
  }
  assert.throws(()=>parseLiveArguments([...args,"--client","4"]));
});
test("only exact successful fresh API read paths are counted; no foreign client or origin",()=>{
  const base={url:"https://api.example/api/clients/3/chrome-status?secret=ignored",status:200};
  assert.equal(exactApiRead(base,"https://api.example",3),"control_room");
  for(const changes of [{status:403},{fromDiskCache:true},{fromServiceWorker:true},
    {url:"https://other.example/api/clients/3/chrome-status"},
    {url:"https://api.example/api/clients/4/chrome-status"}])
    assert.equal(exactApiRead({...base,...changes},"https://api.example",3),null);
});
test("video requires compositor frame advancement and same native geometry",()=>{
  const first={ready:true,time:10,presentedFrames:20,width:1920,height:1080};
  const next={...first,time:11,presentedFrames:22};
  assert.equal(advancingVideo(first,next),true);
  for(const last of [{...first},{...next,ready:false},{...next,width:0},
    {...next,width:1280},{...next,presentedFrames:20},{...next,presentedFrames:19},
    {...next,presentedFrames:undefined},{...next,time:10},null])
    assert.equal(advancingVideo(first,last),false);
});
test("RD observation requires same actual viewer document, bidirectional status and geometry",()=>{
  const first={connected:true,documentEpoch:123,width:1920,height:1080};
  assert.equal(sameRdp(first,{...first}),true);
  for(const last of [{...first,connected:false},{...first,documentEpoch:124},
    {...first,width:0},null])assert.equal(sameRdp(first,last),false);
});
test("incomplete observations cannot emit a complete report or authorize a release",()=>{
  assert.throws(()=>liveReport({clientId:3,commit:"a".repeat(40),observations:{}}));
  const keys=["release_administration","rd_connection","livestream_initial_playback",
    "short_real_tab_switch","hidden_timeout_and_resume","absolute_timeout_and_restart",
    "rd_connection_preserved","control_room_system","control_room_network",
    "control_room_configuration","control_room_diagnostics"];
  const observations=Object.fromEntries(keys.map(k=>[k,true]));
  const report=liveReport({clientId:3,commit:"a".repeat(40),backendCommit:"b".repeat(40),observations,checkpoints:checkpointFixture()});
  assert.equal(report.physical_qualification,false);
  assert.equal(report.server_installation_binding_verified,true);
  assert.equal(report.trusted_browser_receipt_verified,false);
  assert.equal(report.promotion_authorized,false);
  assert.equal(report.deployment_authorized,false);
  observations.rd_connection=false;
  assert.throws(()=>liveReport({clientId:3,commit:"a".repeat(40),backendCommit:"b".repeat(40),observations,checkpoints:checkpointFixture()}));
});

function checkpointFixture(){
  const base={schema_version:2,client_id:3,runtime_commit:"b".repeat(40),epoch:"c".repeat(64),
    session:"d".repeat(64),control_room_projection_verified:true,
    release_administration_projection_verified:true,physical_qualification:false,
    promotion_authorized:false,deployment_authorized:false};
  return [0,1,2,3].map(i=>({...base,sampled_at:new Date(1000*i).toISOString(),
    rd_present:i>0,rd:i?"e".repeat(64):null,media:i===1||i===2?{generation:"f".repeat(64),sequence:i}:null}));
}
test("server checkpoint correlation requires same session, epoch, native relay and actual HLS advancement",()=>{
  const expected={clientId:3,backendCommit:"b".repeat(40)};
  assert.equal(verifyServerCorrelation(...checkpointFixture(),expected),true);
  for(const mutate of [
    a=>a[1].client_id=4,a=>a[2].runtime_commit="a".repeat(40),a=>a[3].epoch="a".repeat(64),
    a=>a[2].session="a".repeat(64),a=>a[2].rd="a".repeat(64),
    a=>a[2].media.generation="a".repeat(64),a=>a[2].media.sequence=1,
    a=>a[2].sampled_at=a[1].sampled_at,a=>a[2].promotion_authorized=true,
    a=>a[0].rd="e".repeat(64),a=>a[0].rd_present=true,a=>a[1].rd_present=false,
    a=>a[1].media.raw_token="unexpected",a=>a[1].unknown=true,a=>a[1].schema_version=1,
    a=>a[1].control_room_projection_verified=false]){
    const a=checkpointFixture();mutate(a);
    assert.throws(()=>verifyServerCorrelation(...a,expected));
  }
  assert.throws(()=>validateCheckpoint(null,expected));
});

test("fresh network observation requires a new completed exact request and rejects cached, redirected, failed and foreign responses",()=>{
  let now=100;
  const n=createLiveNetworkObservation({apiOrigin:"https://api.example",clientId:3,now:()=>++now});
  const url="https://api.example/api/clients/3/chrome-status";
  const request=(id,changes={})=>n.observe("Network.requestWillBeSent",
    {requestId:id,request:{url,method:"GET",...changes}});
  const response=(id,changes={})=>n.observe("Network.responseReceived",
    {requestId:id,response:{url,status:200,...changes}});
  const finish=id=>n.observe("Network.loadingFinished",{requestId:id});
  request("old");response("old");
  assert.equal(n.after("control_room"),false);
  const mark=n.mark();finish("old");
  assert.equal(n.after("control_room",mark),false);
  assert.equal(n.after("control_room"),true);
  request("fresh");response("fresh");finish("fresh");
  assert.equal(n.after("control_room",mark),true);
  assert.deepEqual(n.latestProjectionRequest("control_room",mark),{requestId:"fresh",sequence:2});
  assert.equal(n.latestProjectionRequest("control_room",n.mark()),null);
  assert.ok(n.first("control_room").sequence<n.latest("control_room").sequence);
  const last=n.mark();
  for(const [id,changes] of [["post",{method:"POST"}],["foreign",{url:url.replace("/3/","/4/")}]]){
    request(id,changes);response(id);finish(id);
  }
  for(const [id,changes] of [["disk",{fromDiskCache:true}],["worker",{fromServiceWorker:true}],
    ["prefetch",{fromPrefetchCache:true}],["bad",{status:403}],["foreignresponse",{url:url.replace("/3/","/4/")}]]){
    request(id);response(id,changes);finish(id);
  }
  request("cached");response("cached");n.observe("Network.requestServedFromCache",{requestId:"cached"});finish("cached");
  request("failed");response("failed");n.observe("Network.loadingFailed",{requestId:"failed"});finish("failed");
  request("redirect");n.observe("Network.requestWillBeSent",{requestId:"redirect",redirectResponse:{status:302},
    request:{url,method:"GET"}});response("redirect");finish("redirect");
  assert.equal(n.after("control_room",last),false);
  const beat="https://api.example/api/livestream-v2/hls/3/viewer-heartbeat";
  request("beat",{url:beat,method:"POST"});response("beat",{url:beat});finish("beat");
  assert.equal(n.after("viewer_heartbeat",last),true);
  assert.equal(n.latestProjectionRequest("viewer_heartbeat",0),null);
  assert.equal(n.latestProjectionRequest("control_room",last),null);
  assert.deepEqual(Object.keys(n.first("viewer_heartbeat")).sort(),["completedAt","sequence","startedAt"]);
});
test("real hidden interval is bounded, and absolute expiry uses original navigation and heartbeat rather than playback",()=>{
  assert.deepEqual(hiddenDuration({hideStarted:0,hiddenObserved:100,showStarted:27100,visibleObserved:27300}),
    {minimum:27000,maximum:27300});
  assert.throws(()=>hiddenDuration({hideStarted:100,hiddenObserved:0,showStarted:27100,visibleObserved:27300}));
  assert.deepEqual(expiryWindow(1000,4000),{earliest:181000,latest:187000});
  assert.throws(()=>expiryWindow(1000,32000));
  assert.throws(()=>expiryWindow(1000,0));
});

test("real short tab switch targets the interior but still requires the unchanged measured bounds",()=>{
  assert.equal(SHORT_REAL_TAB_SWITCH_TARGET_MS,28000);
  assert.ok(shortTabSwitchWithinBounds({minimum:27000,maximum:29999.999}));
  assert.ok(shortTabSwitchWithinBounds({minimum:27999.25,maximum:28250}));
  assert.equal(shortTabSwitchWithinBounds({minimum:26999.999,maximum:28000}),false);
  assert.equal(shortTabSwitchWithinBounds({minimum:28000,maximum:30000}),false);
  assert.equal(shortTabSwitchWithinBounds({minimum:28000,maximum:27999}),false);
  assert.equal(shortTabSwitchWithinBounds({minimum:NaN,maximum:28000}),false);
  assert.equal(shortTabSwitchWithinBounds(null),false);
});

test("receipt recovery counts only the exact completed watched GET and detects new order POST",()=>{
  const n=createLiveNetworkObservation({apiOrigin:"https://api.example",clientId:3});
  const id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
  const path="https://api.example/api/clientflow/standard-deployments/managed/receipts/"+id;
  const mark=n.watchOrderReceipt("update",id);
  function complete(requestId,url,method="GET"){
    n.observe("Network.requestWillBeSent",{requestId,request:{url,method}});
    n.observe("Network.responseReceived",{requestId,response:{url,status:200}});
    n.observe("Network.loadingFinished",{requestId});
  }
  complete("foreign",path.replace("api.example","other.example"));
  complete("wrong",path.replace(id,"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"));
  complete("wrong-method",path,"POST");
  assert.equal(n.after("order_receipt",mark),false);
  complete("real",path);
  assert.equal(n.after("order_receipt",mark),true);
  assert.equal(n.orderWriteSeen(),false);
  const next=n.watchOrderReceipt("server",id);
  complete("old",path);
  assert.equal(n.after("order_receipt",next),false);
  complete("rollback","https://api.example/api/clientflow/release-administration/rollback/clients/3/orders/"+id);
  assert.equal(n.after("order_receipt",next),true);
  complete("write","https://api.example/api/clientflow/standard-deployments/managed","POST");
  assert.equal(n.orderWriteSeen(),true);
});

test("release namespace writes are blocked before dispatch; only one armed evidence POST",()=>{
  const config={origin:"https://display.example",apiOrigin:"https://api.example",clientId:3};
  const guard=createReleaseWriteGuard(config);
  const admin=config.apiOrigin+"/api/clientflow/release-administration";
  const evidence=config.origin+"/api/clientflow/release-administration/live-browser-receipt/3";
  assert.equal(guard.patterns.length,4);
  assert.equal(guard.decide(admin,"GET"),true);
  assert.equal(guard.decide(evidence,"OPTIONS"),true);
  guard.assertClean();
  guard.arm();
  assert.equal(guard.decide(evidence,"POST"),true);
  guard.assertConsumed();
  assert.equal(guard.decide(evidence,"POST"),false);
  assert.throws(()=>guard.assertClean());
  assert.throws(()=>guard.arm());
  for(const [url,method,armed] of [
    [evidence,"POST",false],
    [evidence+"?other=1","POST",true],
    [evidence.replace("/3","/4"),"POST",true],
    [evidence.replace(config.origin,config.apiOrigin),"POST",true],
    [evidence.replace(config.origin,"https://other.example"),"POST",true],
    [evidence,"PATCH",true],
    [admin+"/rollback/clients/3/orders","POST",true],
    [admin+"/retention/clients/3/operation/abandon","POST",true],
    [config.apiOrigin+"/api/clientflow/standard-deployments/managed","POST",true],
    [config.origin+"/api/clients/3/clientflow-deployments","POST",true],
    [admin,"DELETE",true],
  ]){
    const isolated=createReleaseWriteGuard(config);
    if(armed)isolated.arm();
    assert.equal(isolated.decide(url,method),false);
    assert.throws(()=>isolated.assertClean());
  }
  const failed=createReleaseWriteGuard(config);
  failed.arm();failed.failed();
  assert.throws(()=>failed.assertConsumed());
});


test("desktop lifecycle evidence binds warm switch, timeout, resume and explicit restart to exact leases",()=>{
  let now=0;
  const n=createLiveNetworkObservation({apiOrigin:"https://api.example",clientId:3,now:()=>now});
  const group="a".repeat(32),nextGroup="b".repeat(32);
  const initial="cf-viewer-v3-"+group+"-"+group;
  const resumed="cf-viewer-v3-"+group+"-"+"c".repeat(32);
  const restarted="cf-viewer-v3-"+nextGroup+"-"+nextGroup;
  let seq=0;
  function request(key,id,source,at,{status=200,extra={}}={}){
    now=at;
    const url="https://api.example/api/livestream-v2/hls/3/viewer-"+key;
    const requestId=String(++seq);
    n.observe("Network.requestWillBeSent",{requestId,request:{url,method:"POST",
      postData:JSON.stringify({viewer_id:id,source,...extra})}});
    n.observe("Network.responseReceived",{requestId,response:{url,status}});
    n.observe("Network.loadingFinished",{requestId});
  }
  request("heartbeat",initial,"desktop_visible:1",10);
  const first=requireViewerHeartbeat(n.viewerRequestsSince());
  assert.equal(first.id,initial);
  const short=n.mark();
  request("heartbeat",initial,"desktop_hidden:2",100);
  request("heartbeat",initial,"desktop_visible:3",27100);
  const warm=n.viewerRequestsSince(short);
  assert.equal(requireViewerHeartbeat(warm,{previous:first,mode:"warm"}).id,initial);
  assert.throws(()=>requireViewerHeartbeat(warm.slice(1),{previous:first,mode:"warm"}));
  assert.throws(()=>requireViewerHeartbeat([...warm,{...warm[0],key:"viewer_leave"}],{previous:first,mode:"warm"}));
  const hidden=n.mark();
  request("heartbeat",initial,"desktop_hidden:4",30000);
  request("leave",initial,"desktop_hidden_timeout",60000);
  const retirement=n.viewerRequestsSince(hidden);
  assert.equal(requireViewerRetirement(retirement,first,"desktop_hidden_timeout",60000,62000).startedAt,60000);
  assert.throws(()=>requireViewerRetirement(retirement,first,"desktop_absolute_timeout",60000,62000));
  assert.throws(()=>requireViewerRetirement(retirement,first,"desktop_hidden_timeout",60001,62000));
  assert.throws(()=>requireViewerRetirement(retirement.map(r=>({...r,completedAt:null})),first,"desktop_hidden_timeout",60000,62000));
  const resume=n.mark();
  request("leave",initial,"client_details_livestream_late_heartbeat",62001);
  request("heartbeat",resumed,"desktop_visible:5",62002);
  const second=requireViewerHeartbeat(n.viewerRequestsSince(resume),{previous:first,mode:"resume"});
  assert.equal(second.id,resumed);
  assert.throws(()=>requireViewerHeartbeat(n.viewerRequestsSince(resume),{previous:first,mode:"restart"}));
  const expiry=n.mark();
  request("leave",resumed,"desktop_absolute_timeout",180010);
  requireViewerRetirement(n.viewerRequestsSince(expiry),second,"desktop_absolute_timeout",180000,183010);
  const restart=n.mark();
  request("heartbeat",restarted,"desktop_visible:5",182000);
  assert.equal(requireViewerHeartbeat(n.viewerRequestsSince(restart),{previous:second,mode:"restart"}).id,restarted);
  assert.throws(()=>requireViewerHeartbeat(n.viewerRequestsSince(restart),{previous:second,mode:"resume"}));
  const invalid=n.mark();
  request("heartbeat",restarted,"desktop_visible:5",182001,{extra:{secret:"never retain"}});
  assert.equal(n.viewerRequestsSince(invalid)[0].viewer,null);
  assert.throws(()=>requireViewerHeartbeat(n.viewerRequestsSince(invalid)));
  const rejected=n.mark();
  request("heartbeat",restarted,"desktop_visible:5",182002,{status:403});
  assert.equal(n.viewerRequestsSince(rejected)[0].completedAt,null);
  assert.throws(()=>requireViewerHeartbeat(n.viewerRequestsSince(rejected)));
  for(let i=0;i<129;i++)request("heartbeat",restarted,"desktop_visible:5",183000+i);
  assert.throws(()=>n.viewerRequestsSince());
});


test("cookie-backed qualification uses only exact same-origin evidence routes; production reads remain direct",()=>{
  const config={origin:"https://display.example",apiOrigin:"https://api.example",clientId:3};
  for(const operation of ["checkpoint","order-receipts","receipt"]){
    assert.equal(liveOperatorEvidenceUrl(config,operation),
      config.origin+"/api/clientflow/release-administration/live-browser-"+operation+"/3");
  }
  for(const operation of ["../receipt","update","receipt?x=1",null])
    assert.throws(()=>liveOperatorEvidenceUrl(config,operation));
  for(const origin of ["http://display.example","https://user@display.example","https://display.example/path"])
    assert.throws(()=>liveOperatorEvidenceUrl({...config,origin},"receipt"));
  assert.throws(()=>liveOperatorEvidenceUrl({...config,clientId:0},"receipt"));
  const direct={url:config.apiOrigin+"/api/clients/3/chrome-status",status:200};
  assert.equal(exactApiRead(direct,config.apiOrigin,3),"control_room");
  assert.equal(exactApiRead({...direct,url:direct.url.replace(config.apiOrigin,config.origin)},config.apiOrigin,3),null);
  const same={...config,apiOrigin:config.origin};
  const guard=createReleaseWriteGuard(same);
  guard.arm();
  assert.equal(guard.decide(liveOperatorEvidenceUrl(same,"receipt"),"POST"),true);
  guard.assertConsumed();
});

test("trusted runner must match the admitted backend and configured key before physical interaction",()=>{
  const keyId="a".repeat(64),commit="b".repeat(40);
  const inventory={client_id:3};
  const admitted={status:200,keyId,runtime:commit,inventory};
  assert.equal(requireTrustedHistoryAdmission(admitted,keyId,commit),inventory);
  for(const changes of [{status:401},{status:403},{status:503},{keyId:null},
    {keyId:"c".repeat(64)},{runtime:"d".repeat(40)},{inventory:null}]){
    assert.throws(()=>requireTrustedHistoryAdmission({...admitted,...changes},keyId,commit));
  }
});
test("checkpoint admission retries only pending evidence, and requires exact live relay at every concurrent checkpoint",()=>{
  assert.equal(checkpointResponsePending({status:409,value:null}),true);
  assert.equal(checkpointResponsePending({status:200,value:{}}),false);
  for(const status of [401,403,429,500,503])assert.throws(()=>checkpointResponsePending({status,value:null}));
  assert.throws(()=>checkpointResponsePending({status:200,value:null}));
  const [baseline,first,last,final]=checkpointFixture();
  assert.equal(checkpointReady(null,"baseline"),false);
  assert.equal(checkpointReady(baseline,"baseline"),true);
  assert.throws(()=>checkpointReady(first,"baseline"));
  assert.equal(checkpointReady(first,"overlap",baseline),true);
  assert.equal(checkpointReady({...last,rd:null,media:null},"overlap",first),false);
  assert.equal(checkpointReady({...last,media:first.media},"overlap",first),false);
  assert.equal(checkpointReady(last,"overlap",first),true);
  assert.equal(checkpointReady({...final,rd:null,media:null},"final",last),false);
  assert.throws(()=>checkpointReady({...final,rd:"f".repeat(64)},"final",last));
  assert.throws(()=>checkpointReady({...final,epoch:"f".repeat(64)},"final",last));
  assert.equal(checkpointReady(final,"final",last),true);
});


test("live login is restricted to the canonical deployment before launching the browser",()=>{
  const config={...parseLiveArguments(args),origin:"https://display.planiq.dk",
    apiOrigin:"https://api.display.planiq.dk",backendCommit:"a".repeat(40)};
  assert.equal(requireLiveOperatorDeployment(config),config);
  for(const changed of [{origin:"https://display.example"},{apiOrigin:"https://api.example"},
    {origin:"https://display.planiq.dk.evil.example"},{origin:"https://display.planiq.dk:444"},
    {backendCommit:"b".repeat(40)},{clientId:2147483648},{clientId:0}]){
    assert.throws(()=>requireLiveOperatorDeployment({...config,...changed}));
  }
});
test("headed browser inherits only explicitly required graphical session environment",()=>{
  const expected={PATH:"/usr/bin",HOME:"/home/runner",LANG:"da_DK.UTF-8",
    DISPLAY:":0",WAYLAND_DISPLAY:"wayland-0",XDG_RUNTIME_DIR:"/run/user/1000",
    DBUS_SESSION_BUS_ADDRESS:"unix:path=/run/user/1000/bus",XAUTHORITY:"/home/runner/.Xauthority"};
  assert.deepEqual(liveOperatorChromeEnvironment({...expected,
    CLIENTFLOW_OPERATOR_BROWSER_SIGNING_KEY_FILE:"/private/key",
    DATABASE_URL:"test-only",SECRET_KEY:"test-only",GITHUB_TOKEN:"test-only",
    ACTIONS_ID_TOKEN_REQUEST_TOKEN:"test-only",NODE_OPTIONS:"test-only",
    LD_PRELOAD:"test-only",DYLD_INSERT_LIBRARIES:"test-only",HTTPS_PROXY:"test-only",
    CHROME_REMOTE_DESKTOP_PIN:"test-only",LC_MALICIOUS:"test-only"}),expected);
});
test("pre-login public frontend metadata is exact, bounded, and non-authenticating",async()=>{
  const config={...parseLiveArguments(args),origin:"https://display.planiq.dk",
    apiOrigin:"https://api.display.planiq.dk",backendCommit:"a".repeat(40)};
  const url=config.origin+"/release.json";
  const valid={product:"PlanIQ Display",component:"frontend",commit:config.commit};
  function reply(value,{status=200,type="application/json",address=url}={}){
    const response=new Response(JSON.stringify(value),{status,headers:{"content-type":type}});
    Object.defineProperty(response,"url",{value:address});
    return response;
  }
  assert.equal(await verifyLiveOperatorPreflight(config,async(address,options)=>{
    assert.equal(address,url);assert.equal(options.method,"GET");
    assert.equal(options.credentials,"omit");assert.equal(options.cache,"no-store");
    assert.equal(options.redirect,"error");assert.equal(options.headers.Authorization,undefined);
    assert.ok(options.signal instanceof AbortSignal);
    return reply(valid);
  }),true);
  for(const response of [reply({...valid,commit:"b".repeat(40)}),reply({...valid,component:"backend"}),
    reply(valid,{status:302}),reply(valid,{type:"text/html"}),
    reply(valid,{address:"https://other.example/release.json"}),
    reply({...valid,padding:"x".repeat(17000)})]){
    await assert.rejects(verifyLiveOperatorPreflight(config,async()=>response));
  }
  let called=false;
  await assert.rejects(verifyLiveOperatorPreflight({...config,origin:"https://other.example"},
    async()=>{called=true;return reply(valid);}));
  assert.equal(called,false);
});

const receiptUrl="https://display.example/api/clientflow/release-administration/live-browser-receipt/3";
const signedBody=JSON.stringify({report:{fixture:true},signature:"a".repeat(128)});
const acceptedReceipt={trusted_browser_receipt_verified:true,physical_qualification:false,
  promotion_authorized:false,deployment_authorized:false,receipt_id:"aaaaaaaa-aaaa-5aaa-8aaa-aaaaaaaaaaaa"};

test("trusted receipt response budgets are bounded by the unchanged server freshness window",()=>{
  assert.equal(TRUSTED_RECEIPT_FETCH_MS,35000);
  assert.equal(TRUSTED_RECEIPT_CDP_MS,40000);
  assert.ok(TRUSTED_RECEIPT_FETCH_MS<TRUSTED_RECEIPT_CDP_MS&&TRUSTED_RECEIPT_CDP_MS<45000);
});

test("serialized ordinary browser receipt sends exactly one guarded same-origin POST and awaits acceptance",async()=>{
  let calls=0;
  let respond;
  const wait=new Promise(resolve=>{respond=resolve;});
  // Exercise the exact function serialization used by Runtime.evaluate.
  const sandbox={AbortSignal,fetch:async(url,options)=>{
    calls++;
    assert.equal(url,receiptUrl);
    assert.equal(options.body,signedBody);
    assert.equal(options.method,"POST");
    assert.equal(options.credentials,"same-origin");
    assert.equal(options.mode,"same-origin");
    assert.equal(options.redirect,"error");
    assert.equal(options.cache,"no-store");
    assert.equal(options.headers["Content-Type"],"application/json");
    assert.equal(options.signal.aborted,false);
    return wait;
  }};
  const pending=vm.runInNewContext(`(${fetchTrustedBrowserReceipt.toString()})(${JSON.stringify(receiptUrl)},
    ${JSON.stringify(signedBody)},${TRUSTED_RECEIPT_FETCH_MS})`,sandbox);
  assert.equal(calls,1);
  respond({status:200,json:async()=>({...acceptedReceipt,unexpected:"never exported"})});
  const result=await pending;
  assert.deepEqual(trustedReceiptOutcome(result),{status:200,outcome:"accepted",receiptId:acceptedReceipt.receipt_id});
  assert.equal(Object.hasOwn(result,"unexpected"),false);
  assert.equal(calls,1);
});

test("receipt timeout or transport failure fails closed without a second POST or raw error",async()=>{
  let calls=0;
  const result=await fetchTrustedBrowserReceipt(receiptUrl,signedBody,15,async(_url,{signal})=>{
    calls++;
    return new Promise((_resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error("fixture backup")),200);
      signal.addEventListener("abort",()=>{
        clearTimeout(timer);
        reject(Error("sensitive fixture"));
      },{once:true});
    });
  });
  assert.deepEqual(trustedReceiptOutcome(result),{status:0,outcome:"timeout"});
  assert.equal(calls,1);
  assert.deepEqual(await fetchTrustedBrowserReceipt(receiptUrl,signedBody,1000,async()=>{
    calls++;throw Error("sensitive fixture");
  }),{status:0,outcome:"transport_error"});
  assert.equal(calls,2);
});

test("HTTP failure does not read an error body; malformed, denied or authorizing receipt is never accepted",async()=>{
  let jsonReads=0;
  for(const status of [401,403,409,413,429,499,500,503]){
    const result=await fetchTrustedBrowserReceipt(receiptUrl,signedBody,1000,async()=>({
      status,json:async()=>{jsonReads++;throw Error("must not read error body");}
    }));
    assert.deepEqual(trustedReceiptOutcome(result),{status,outcome:"http_rejected"});
  }
  assert.equal(jsonReads,0);
  assert.deepEqual(await fetchTrustedBrowserReceipt(receiptUrl,signedBody,1000,async()=>({
    status:200,json:async()=>{throw Error("sensitive fixture");}
  })),{status:200,outcome:"invalid_json"});
  for(const value of [null,{}, ...Object.keys(acceptedReceipt).map(key=>({
    ...acceptedReceipt,[key]:key==="receipt_id"?"unknown":!acceptedReceipt[key]
  }))]){
    const result=await fetchTrustedBrowserReceipt(receiptUrl,signedBody,1000,async()=>({
      status:200,json:async()=>value
    }));
    assert.deepEqual(trustedReceiptOutcome(result),{status:200,outcome:"invalid_receipt"});
  }
});

test("receipt response classification rejects injected status and outcome or incomplete acceptance flags",()=>{
  for(const value of [null,{status:200,outcome:"secret"},
    {status:"200",outcome:"accepted"},
    {status:200,outcome:"accepted",receiptId:acceptedReceipt.receipt_id},
    {status:200,outcome:"http_rejected"},{status:409,outcome:"invalid_json"},
    {status:200,outcome:"accepted",receiptId:acceptedReceipt.receipt_id,
      ...acceptedReceipt,promotion_authorized:true}]){
    assert.throws(()=>trustedReceiptOutcome(value));
  }
  assert.deepEqual(trustedReceiptOutcome({status:409,outcome:"http_rejected",detail:"secret"}),
    {status:409,outcome:"http_rejected"});
});

test("receipt body timeout is distinguished from malformed JSON, without retrying",async()=>{
  let posts=0,reads=0;
  const result=await fetchTrustedBrowserReceipt(receiptUrl,signedBody,15,async(_url,{signal})=>{
    posts++;
    return {status:200,json:async()=>{
      reads++;
      return new Promise((_resolve,reject)=>{
        const timer=setTimeout(()=>reject(Error("fixture backup")),200);
        signal.addEventListener("abort",()=>{
          clearTimeout(timer);
          reject(Error("sensitive fixture"));
        },{once:true});
      });
    }};
  });
  assert.deepEqual(result,{status:200,outcome:"timeout"});
  assert.equal(posts,1);
  assert.equal(reads,1);
});
