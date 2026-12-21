import test from "node:test";
import assert from "node:assert/strict";
import {createLiveNetworkObservation,waitForOrdinaryLogin} from "../scripts/liveOperatorQualificationContract.mjs";

const origin="https://display.planiq.dk";
const apiOrigin="https://api.display.planiq.dk";
const config={origin,apiOrigin,clientId:3};
const token=origin+"/api/auth/token";
const apiToken=apiOrigin+"/api/auth/token";
const auth=apiOrigin+"/api/auth/me";

function record(n, id, url, method="POST", changes={}, responseUrl=url, finish=true) {
  n.observe("Network.requestWillBeSent",{requestId:id,request:{url,method}});
  n.observe("Network.responseReceived",{requestId:id,response:{url:responseUrl,status:200,...changes}});
  if(finish)n.observe("Network.loadingFinished",{requestId:id});
}

test("same-origin ordinary token POST is an exact completed observation with no body locator",()=>{
  const n=createLiveNetworkObservation(config);
  record(n,"login",token);
  assert.equal(n.after("ordinary_login"),true);
  assert.equal(n.latestProjectionRequest("ordinary_login",0),null);
  assert.equal(n.after("auth"),false);
});

test("direct canonical API token POST remains supported",()=>{
  const n=createLiveNetworkObservation(config);
  record(n,"login",apiToken);
  assert.equal(n.after("ordinary_login"),true);
});

test("query, fragment, credentials, wrong method, foreign domain, failed or cached response, and incomplete requests never count",()=>{
  const n=createLiveNetworkObservation(config);
  record(n,"query",token+"?fake=1");
  record(n,"fragment",token+"#fake");
  record(n,"credentials","https://user@display.planiq.dk/api/auth/token");
  record(n,"wrong_method",token,"GET");
  record(n,"wrong_domain","https://else.example/api/auth/token");
  record(n,"failed",token,"POST",{status:401});
  record(n,"cache",token,"POST",{fromDiskCache:true});
  record(n,"worker",token,"POST",{fromServiceWorker:true});
  record(n,"prefetch",token,"POST",{fromPrefetchCache:true});
  record(n,"incomplete",token,"POST",{},token,false);
  record(n,"cross",token,"POST",{},apiToken);
  record(n,"cross2",apiToken,"POST",{},token);
  n.observe("Network.requestWillBeSent",{requestId:"redirect",request:{url:token,method:"POST"}});
  n.observe("Network.requestWillBeSent",{requestId:"redirect",redirectResponse:{status:307},request:{url:apiToken,method:"POST"}});
  n.observe("Network.responseReceived",{requestId:"redirect",response:{url:apiToken,status:200}});
  n.observe("Network.loadingFinished",{requestId:"redirect"});
  assert.equal(n.after("ordinary_login"),false);
});

test("frontend auth/me and other same-origin reads do not broaden existing API-read admission",()=>{
  const n=createLiveNetworkObservation(config);
  record(n,"auth",origin+"/api/auth/me","GET");
  record(n,"admin",origin+"/api/clientflow/release-administration","GET");
  assert.equal(n.after("auth"),false);
  assert.equal(n.after("release_administration"),false);
});

test("actual same-origin login event triggers one ordinary boot reload and requires a newly completed direct auth GET",async()=>{
  let t=0,reloads=0,progress=[],verified=[];
  const n=createLiveNetworkObservation({...config,now:()=>t});
  record(n,"token",token);
  await waitForOrdinaryLogin({
    origin,network:n,now:()=>t,locationState:async()=>({origin,pathname:"/",search:"",hash:""}),
    reload:async()=>{reloads++; record(n,"old",auth,"GET",{},auth,false);},
    sleep:async d=>{t+=d;if(t===600)record(n,"fresh",auth,"GET");},
    progress:x=>progress.push(x),report:x=>verified.push(x)
  });
  assert.equal(reloads,1);
  assert.deepEqual(progress,["LOGIN_POST_OBSERVED","AUTH_BOOT_REQUESTED"]);
  assert.deepEqual(verified,[{authenticated_read_verified:true,reloaded:true}]);
});

test("same-origin login success without fresh auth/me after reload never passes",async()=>{
  let t=0,reloads=0,verified=false;
  const n=createLiveNetworkObservation(config);
  record(n,"token",token);
  await assert.rejects(waitForOrdinaryLogin({
    origin,network:n,now:()=>t,locationState:async()=>({origin,pathname:"/",search:"",hash:""}),
    reload:async()=>{reloads++;},sleep:async d=>{t+=d;},report:()=>{verified=true;}
  }),/deadline exceeded/);
  assert.equal(reloads,1);assert.equal(verified,false);
});
