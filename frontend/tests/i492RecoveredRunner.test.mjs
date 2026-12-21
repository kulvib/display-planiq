import test from "node:test";
import assert from "node:assert/strict";
import {reportedRdpGeometry,createRdpReadiness,observeShortTabSwitch,waitForOrdinaryLogin,createLiveNetworkObservation} from "../scripts/liveOperatorQualificationContract.mjs";
const expected={width:2560,height:1080};
const sample={...expected,connected:true,documentEpoch:23,fitReady:true};
test("readiness rejects transient and waits for three stable fitted observations over 1500ms",()=>{
  let t=0;const ready=createRdpReadiness(expected,()=>t);
  assert.equal(ready({...sample,width:300,height:150}),false);
  t=100;assert.equal(ready(sample),false);
  t=850;assert.equal(ready(sample),false);
  t=1599;assert.equal(ready(sample),false);
  t=1600;assert.equal(ready(sample),sample);
});
test("fit change clears the stable epoch's sample window",()=>{
  let t=0;const ready=createRdpReadiness(expected,()=>t);
  assert.equal(ready(sample),false);
  t=900;assert.equal(ready({...sample,fitReady:false}),false);
  t=1000;assert.equal(ready(sample),false);
  t=2000;assert.equal(ready(sample),false);
  t=2500;assert.equal(ready(sample),sample);
});
test("document replacement and disconnect cannot be accepted as stable",()=>{
  for(const changed of [{...sample,documentEpoch:24},{...sample,connected:false},null]){
    const ready=createRdpReadiness(expected,()=>0);ready(sample);
    assert.throws(()=>ready(changed),/document or connection/);
  }
});
test("reported geometry is content-free, exact client and bounded",()=>{
  const data={client_id:3,display_resolution_current_width:2560,display_resolution_current_height:1080};
  assert.deepEqual(reportedRdpGeometry(data,3),expected);
  assert.throws(()=>reportedRdpGeometry(data,4));
  for(const width of [0,8193,12.5,"2560"])assert.throws(()=>reportedRdpGeometry({...data,display_resolution_current_width:width},3));
  assert.throws(()=>reportedRdpGeometry({...data,display_resolution_current_width:8192,display_resolution_current_height:8192},3));
});
test("bounded actual tab switch accepts precisely within unchanged 27–30s",async()=>{
  let t=0;const b=await observeShortTabSwitch({now:()=>t,sleep:async d=>{t+=d},
    activateOther:async()=>{t+=110},requireHidden:async()=>{t+=190},activateClient:async()=>{t+=220}});
  assert.equal(b.minimum,27100);assert.equal(b.maximum,27620);
});
test("late show or hidden confirmation is rejected, never widened",async()=>{
  for(const [h,s] of [[200,3000],[3000,200]]){
    let t=0;await assert.rejects(observeShortTabSwitch({now:()=>t,sleep:async d=>{t+=d},
      activateOther:async()=>{},requireHidden:async()=>{t+=h},activateClient:async()=>{t+=s}}),/Short switch exceeded boundary/);
  }
});
test("login reloads once after real successful login, requires fresh auth read",async()=>{
  let t=0,reloads=0,authSequence=0;
  let state={origin:"https://display.planiq.dk",pathname:"/",search:"",hash:""};
  const network={after:(k,m=0)=>k==="ordinary_login"?true:authSequence>m,mark:()=>5};
  await waitForOrdinaryLogin({origin:state.origin,network,locationState:async()=>state,
    now:()=>t,sleep:async d=>{t+=d;if(t>600)authSequence=6},reload:async()=>{reloads++;authSequence=5}});
  assert.equal(reloads,1);
});
test("foreign origin rejected and no auth without a completed fresh GET",async()=>{
  for(const pathname of ["/login","/"]){
    let t=0,reloads=0;
    await assert.rejects(waitForOrdinaryLogin({origin:"https://display.planiq.dk",
      network:{after:()=>false,mark:()=>1},locationState:async()=>({origin:"https://display.planiq.dk",pathname,search:"",hash:""}),
      now:()=>t,sleep:async d=>{t+=d},reload:async()=>{reloads++}}),/deadline/);
    assert.equal(reloads,0);
  }
  await assert.rejects(waitForOrdinaryLogin({origin:"https://display.planiq.dk",network:{after:()=>true},
    now:()=>0,sleep:async()=>{},reload:async()=>{},locationState:async()=>({origin:"https://wrong.example"})}),/canonical origin/);
});
test("only exact completed auth-token POST counts; no credential body read",()=>{
  const apiOrigin="https://api.display.planiq.dk";
  const n=createLiveNetworkObservation({apiOrigin,clientId:3});
  const track=(id,url,verb,status)=>{
    n.observe("Network.requestWillBeSent",{requestId:id,request:{url,method:verb}});
    n.observe("Network.responseReceived",{requestId:id,response:{url,status}});
    n.observe("Network.loadingFinished",{requestId:id});
  };
  track("a",apiOrigin+"/api/auth/token?unexpected=1","POST",200);
  track("b",apiOrigin+"/api/auth/token","GET",200);
  track("c",apiOrigin+"/api/auth/token","POST",401);
  assert.equal(n.after("ordinary_login"),false);
  track("d",apiOrigin+"/api/auth/token","POST",200);
  assert.equal(n.after("ordinary_login"),true);
  assert.equal(n.latestProjectionRequest("ordinary_login",0),null);
});
