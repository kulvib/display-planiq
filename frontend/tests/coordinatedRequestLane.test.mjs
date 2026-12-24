import test from "node:test";
import assert from "node:assert/strict";
import {createCoordinatedRequestLane,createCoordinatedMediaLoader,
  createCoordinatedContactRetry,createCoordinatedRecoveryBudget,isCoordinatedMediaUnavailable
} from "../src/qualification/coordinatedRequestLane.mjs";

const tick=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};

test("one dispatched exchange, control before queued media; FIFO within priority",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const first=deferred(),called=[];
  const one=lane.enqueue("media",()=>{called.push("segment-1");return first.promise;});
  await tick();
  const second=lane.enqueue("media",()=>{called.push("segment-2");return 2;});
  const hidden=lane.enqueue("control",()=>{called.push("hidden");return 3;});
  const visible=lane.enqueue("control",()=>{called.push("visible");return 4;});
  await tick();
  assert.deepEqual(called,["segment-1"]);
  first.resolve(1);
  assert.deepEqual(await Promise.all([one.promise,second.promise,hidden.promise,visible.promise]),[1,2,3,4]);
  assert.deepEqual(called,["segment-1","hidden","visible","segment-2"]);
});

test("hidden media stays undispatched, controls proceed, queued abort never hits transport",async()=>{
  let showing=false;
  const lane=createCoordinatedRequestLane({visible:()=>showing});
  const called=[];
  const old=lane.enqueue("media",()=>called.push("old"));
  const rejected=assert.rejects(old.promise,{name:"AbortError"});
  const current=lane.enqueue("media",()=>called.push("fresh"));
  await lane.enqueue("control",()=>called.push("hidden")).promise;
  assert.equal(old.cancel(),true);
  await rejected;
  assert.deepEqual(called,["hidden"]);
  showing=true;
  const focus=lane.enqueue("control",()=>called.push("visible"));
  lane.wake();
  await Promise.all([focus.promise,current.promise]);
  assert.deepEqual(called,["hidden","visible","fresh"]);
});

test("queue bound reserves room for viewer controls",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>false});
  const entries=Array.from({length:4},()=>lane.enqueue("media",()=>assert.fail("Hidden media dispatched")));
  await assert.rejects(lane.enqueue("media",()=>assert.fail()).promise,/queue full/);
  assert.equal(await lane.enqueue("control",()=>42).promise,42);
  for(const entry of entries){
    const rejected=assert.rejects(entry.promise,{name:"AbortError"});
    assert.equal(entry.cancel(),true);
    await rejected;
  }
});

class InnerLoader{
  constructor(){this.stats={aborted:false};this.destroyed=false;}
  load(context,config,cb){this.config=config;this.context=context;this.cb=cb;}
  destroy(){this.destroyed=true;}
}
const config={loadPolicy:{maxTimeToFirstByteMs:10000,maxLoadTimeMs:120000,errorRetry:{maxNumRetry:4},timeoutRetry:{maxNumRetry:2}}};

test("abort of dispatched media drains exact inner response before heartbeat",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const Loader=createCoordinatedMediaLoader(InnerLoader,lane);
  const old=new Loader({}),next=new Loader({});
  const calls=[];
  old.load({url:"old"},config,{onAbort:()=>calls.push("abort"),onSuccess:()=>assert.fail("Retired delivered")});
  await tick();
  assert.equal(old.inner.config.loadPolicy.errorRetry,null);
  assert.equal(old.inner.config.loadPolicy.timeoutRetry,null);
  assert.equal(config.loadPolicy.errorRetry.maxNumRetry,4);
  old.abort();old.destroy();
  assert.equal(old.stats.aborted,true);
  assert.equal(old.inner.stats.aborted,false);
  assert.equal(old.inner.destroyed,false);
  next.load({url:"next"},config,{onSuccess:()=>calls.push("next")});
  const control=lane.enqueue("control",()=>calls.push("heartbeat"));
  await tick();
  assert.deepEqual(calls,["abort"]);
  assert.equal(next.inner.cb,undefined);
  old.inner.cb.onSuccess({data:"discarded"},old.inner.stats,{},null);
  await control.promise;await tick();
  assert.equal(old.inner.destroyed,true);
  assert.deepEqual(calls,["abort","heartbeat"]);
  next.inner.cb.onSuccess({data:"fresh"},next.inner.stats,{},null);
  await tick();
  assert.deepEqual(calls,["abort","heartbeat","next"]);
});

test("queued HLS destruction and inner HTTP failure preserve strict denial",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const Loader=createCoordinatedMediaLoader(InnerLoader,lane);
  const one=new Loader({}),queued=new Loader({});
  const calls=[];
  one.load({},config,{onError:error=>calls.push(error.code)});
  await tick();
  queued.load({},config,{onSuccess:()=>assert.fail(),onError:()=>assert.fail()});
  queued.destroy();
  await tick();
  assert.equal(queued.inner.cb,undefined);
  one.inner.cb.onError({code:503,text:"Unavailable"},{},null,one.inner.stats);
  await tick();
  assert.deepEqual(calls,[503]);
  assert.equal(await lane.enqueue("control",()=>true).promise,true);
});

test("cancel between scheduling and dispatch does not issue HTTP",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const Loader=createCoordinatedMediaLoader(InnerLoader,lane);
  const loader=new Loader({});
  loader.load({},config,{onSuccess:()=>assert.fail()});
  queueMicrotask(()=>loader.destroy());
  await tick();
  assert.equal(loader.inner.cb,undefined);
  assert.equal(await lane.enqueue("control",()=>true).promise,true);
});

test("transport error releases lane and forwards original rejection",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const error=new Error("failed");
  const failed=lane.enqueue("media",()=>{throw error;});
  const good=lane.enqueue("control",()=>42);
  await assert.rejects(failed.promise,e=>e===error);
  assert.equal(await good.promise,42);
});


test("transient media denial may reopen current playlist within the unchanged shared two-rebuild budget",()=>{
  const details={MANIFEST_LOAD_ERROR:"manifestLoadError",LEVEL_LOAD_ERROR:"levelLoadError",FRAG_LOAD_ERROR:"fragLoadError"};
  for(const name of Object.values(details)){
    assert.equal(isCoordinatedMediaUnavailable({fatal:true,details:name,response:{code:503}},details),true);
    for(const code of [401,403,404,500]){
      assert.equal(isCoordinatedMediaUnavailable({fatal:true,details:name,response:{code}},details),false);
    }
  }
  assert.equal(isCoordinatedMediaUnavailable({fatal:false,details:details.FRAG_LOAD_ERROR,response:{code:503}},details),false);
  assert.equal(isCoordinatedMediaUnavailable({fatal:true,details:"mediaError",response:{code:503}},details),false);
  const budget=createCoordinatedRecoveryBudget();
  assert.equal(budget.claim("viewer-generation-epoch",false),false);
  assert.equal(budget.claim("viewer-generation-epoch",true),true);
  assert.equal(budget.claim("viewer-generation-epoch",true),true);
  assert.equal(budget.claim("viewer-generation-epoch",true),false);
  assert.equal(budget.claim("viewer-generation-epoch-2",false),false);
  assert.equal(budget.claim("viewer-generation-epoch",true),false);
  assert.equal(budget.claim("viewer-generation-epoch-2",true),true);
});

test("persistent contact failure allows only two fast actual dispatches then normal cadence",()=>{
  const retry=createCoordinatedContactRetry();
  assert.equal(retry.fastDue(false),true);
  assert.equal(retry.fastDue(true),false);
  assert.equal(retry.regularDue(false),false);
  retry.failure();
  assert.equal(retry.fastDue(true),true);
  retry.fastDispatched();retry.failure();
  assert.equal(retry.fastDue(false),true);
  retry.fastDispatched();retry.failure();
  assert.equal(retry.fastDue(true),false);
  assert.equal(retry.fastDue(false),false);
  assert.equal(retry.regularDue(false),true);
  retry.failure();assert.equal(retry.fastDue(true),false);
  retry.success();assert.equal(retry.fastDue(true),false);
  retry.failure();assert.equal(retry.fastDue(true),true);
});

test("one fragment may overtake a playlist but never a retirement or a second playlist turn",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const calls=[];
  const run=name=>()=>calls.push(name);
  await Promise.all([
    lane.enqueue("media",run("playlist")).promise,
    lane.enqueue("media",run("one"),{fragment:true}).promise,
    lane.enqueue("media",run("two"),{fragment:true}).promise,
    lane.enqueue("media",run("reload")).promise,
    lane.enqueue("control",run("leave")).promise,
  ]);
  assert.deepEqual(calls,["leave","one","playlist","two","reload"]);
});

test("fragment priority uses hls.js context and still drains an aborted request",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const Loader=createCoordinatedMediaLoader(InnerLoader,lane);
  const playlist=new Loader({}),fragment=new Loader({});
  playlist.load({type:"level"},config,{});
  fragment.load({frag:{sn:3}},config,{onSuccess:()=>assert.fail()});
  await tick();
  assert.ok(fragment.inner.cb);
  fragment.destroy();await tick();
  assert.equal(playlist.inner.cb,undefined);
  fragment.inner.cb.onSuccess({},fragment.inner.stats,{},null);
  await tick();
  assert.ok(playlist.inner.cb);
  playlist.inner.cb.onSuccess({},playlist.inner.stats,{},null);
});

test("consume the rest of a live playlist before reloading, with control priority",async()=>{
  let t=0;
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const Loader=createCoordinatedMediaLoader(InnerLoader,lane,{now:()=>t});
  const calls=[];
  function load(context){
    const loader=new Loader({});
    loader.load(context,config,{onSuccess:()=>calls.push(context.frag?.sn??"level")});
    return loader;
  }
  async function finish(loader){
    await tick();
    t+=720;
    loader.inner.cb.onSuccess({},loader.inner.stats,loader.context,null);
    await tick();
  }
  Loader.playlist({live:true,endSN:14});
  const first=load({frag:{sn:12}});
  await tick();
  const level=load({type:"level"});
  await finish(first);
  assert.equal(level.inner.cb,undefined);
  const next=load({frag:{sn:13}});
  await lane.enqueue("control",()=>calls.push("heartbeat")).promise;
  await finish(next);
  assert.equal(level.inner.cb,undefined);
  await finish(load({frag:{sn:14}}));
  await finish(level);
  assert.deepEqual(calls,[12,"heartbeat",13,14,"level"]);
});

test("playlist yield expires on idle, player reset, error and elapsed budget",async()=>{
  for(const reason of ["idle","reset","failure","deadline","cancel"]){
    let t=0;
    const lane=createCoordinatedRequestLane({visible:()=>true});
    const Loader=createCoordinatedMediaLoader(InnerLoader,lane,{now:()=>t});
    Loader.playlist({live:true,endSN:7});
    const frag=new Loader({}),level=new Loader({});
    frag.load({frag:{sn:5}},config,{});
    await tick();
    level.load({type:"level"},config,{});
    t=reason==="deadline"?3201:731;
    if(reason==="failure")frag.inner.cb.onError({code:503});
    else frag.inner.cb.onSuccess({},frag.inner.stats,frag.context,null);
    await tick();
    if(reason==="idle"||reason==="reset"||reason==="cancel"){
      assert.equal(level.inner.cb,undefined);
      if(reason==="idle")t+=161;
      if(reason==="reset")Loader.reset();
      if(reason==="cancel")level.destroy();
      lane.wake();
      await tick();
    }
    if(reason==="cancel")assert.equal(level.inner.cb,undefined);
    else level.inner.cb.onSuccess({},level.inner.stats,level.context,null);
    await tick();
    assert.equal(await lane.enqueue("control",()=>true).promise,true);
  }
});

test("only proven rollover cancels an unavailable buffered fragment, with no wire retry",async()=>{
  for(const reason of ["rolled","listed","wrong-stream","gap","reset","unprimed","forbidden","failed-again"]){
    const lane=createCoordinatedRequestLane({visible:()=>true});
    const mediaPrefix="http://localhost:333/coordinated/media/test/g-test-segment-";
    const Loader=createCoordinatedMediaLoader(InnerLoader,lane,{mediaPrefix});
    if(reason!=="unprimed")Loader.buffered();
    let attempts=0;
    const seen=[];
    async function deny(sn,code=503){
      const f=new Loader({});
      f.load({frag:{sn},url:mediaPrefix+sn+".ts"},config,{
        onSuccess:()=>assert.fail(),onAbort:()=>seen.push("abort"),onError:e=>seen.push(e.code)});
      await tick();
      attempts++;
      f.inner.cb.onError({code});
      await tick();
    }
    await deny(1,reason==="forbidden"?403:503);
    if(reason==="reset")Loader.reset();
    const startSN=reason==="listed"?1:2;
    const fragments=[0,1,2].map(i=>({sn:startSN+i,url:mediaPrefix+(startSN+i)+".ts"}));
    if(reason==="wrong-stream")fragments[1].url="other";
    if(reason==="gap")fragments[2].sn++;
    Loader.playlist({live:true,startSN,endSN:startSN+2,fragments});
    if(reason==="failed-again")await deny(2);
    assert.deepEqual(seen,reason==="failed-again"?["abort",503]:
      reason==="reset"||reason==="rolled"?["abort"]:[reason==="forbidden"?403:503]);
    assert.equal(attempts,reason==="failed-again"?2:1);
  }
});

test("do not transport a queued fragment retired during an in-flight playlist",async()=>{
  const lane=createCoordinatedRequestLane({visible:()=>true});
  const mediaPrefix="http://localhost:333/coordinated/media/fixture/g-generation-segment-";
  const Loader=createCoordinatedMediaLoader(InnerLoader,lane,{mediaPrefix});
  const level=new Loader({}),fragment=new Loader({});
  const fragments=[9,10,11].map(sn=>({sn,url:mediaPrefix+sn+".ts"}));
  Loader.buffered();
  level.load({type:"level"},config,{onSuccess:()=>Loader.playlist({live:true,startSN:9,endSN:11,fragments})});
  await tick();
  let aborted=0;
  fragment.load({frag:{sn:8},url:mediaPrefix+"8.ts"},config,{onAbort:()=>aborted++});
  level.inner.cb.onSuccess({},level.inner.stats,level.context,null);
  await tick();
  assert.equal(aborted,1);
  assert.equal(fragment.inner.cb,undefined);
  assert.equal(await lane.enqueue("control",()=>true).promise,true);
});

test("resumed playback cannot get stranded before a discontinuity or add disjoint reserves",async()=>{
  const {createHlsReserveController}=await import("../src/pages/clientdetailspage/livestreamBrowserTiming.mjs");
  for(const enabled of [false,true]){
    const handlers=new Map();
    const video={currentTime:1,paused:true,readyState:4,seeking:false,plays:0,ranges:[[1,6]],
      get buffered(){return {length:this.ranges.length,start:i=>this.ranges[i][0],end:i=>this.ranges[i][1]};},
      play(){this.plays++;this.paused=false;return Promise.resolve();},
      pause(){this.paused=true;},addEventListener:(name,fn)=>handlers.set(name,fn),
      removeEventListener:name=>handlers.delete(name)};
    const gate=createHlsReserveController(video,enabled?{recoverDisjointRefill:true}:{});
    gate.setTargetDuration(1);
    await tick();
    assert.equal(video.plays,1);
    video.currentTime=5.878;
    handlers.get("waiting")();
    assert.ok(video.paused);
    assert.equal(gate.snapshot().requiredSeconds,2.5);
    video.ranges=[[1,8],[9,11],[12,14]];
    gate.pump();
    assert.equal(video.currentTime,5.878);
    video.ranges=[[1,8],[9,19]];
    video.seeking=true;gate.pump();
    assert.equal(video.currentTime,5.878);
    video.seeking=false;gate.pump();
    assert.equal(video.currentTime,enabled?16.5:5.878);
    assert.equal(video.plays,1);
    handlers.get("seeked")();
    await tick();
    assert.equal(video.plays,enabled?2:1);
    assert.equal(gate.snapshot().requiredSeconds,2.5);
    gate.dispose();
  }
});

test("two successive advertised fragments can both expire before a buffered player catches up",async()=>{
  for(const reason of ["advanced","listed","wrong-stream","wrong-url","reset","unrelated","forbidden","replaced"]){
    const lane=createCoordinatedRequestLane({visible:()=>true});
    const mediaPrefix="http://localhost:333/coordinated/media/fixture/g-generation-segment-";
    const Loader=createCoordinatedMediaLoader(InnerLoader,lane,{mediaPrefix});
    const url=sn=>mediaPrefix+sn+".ts";
    const calls=[],seen=[];
    function level(startSN,foreign=false){
      const fragments=Array.from({length:4},(_,i)=>({sn:startSN+i,url:url(startSN+i)}));
      if(foreign)fragments[1].url="other";
      Loader.playlist({live:true,startSN,endSN:startSN+3,fragments});
    }
    async function deny(sn,code=503,address=url(sn)){
      const loader=new Loader({});
      loader.load({frag:{sn},url:address},config,{
        onSuccess:()=>assert.fail("no media delivered"),
        onAbort:()=>seen.push("abort"),onError:e=>seen.push(e.code)});
      await tick();
      calls.push(sn);
      loader.inner.cb.onError({code});
      await tick();
    }
    level(82);
    Loader.buffered();
    await deny(82);
    level(83);
    assert.deepEqual(seen,["abort"]);
    if(reason==="reset")Loader.reset();
    if(reason==="replaced")level(83);
    const second=reason==="unrelated"?88:83;
    const code=reason==="forbidden"?403:503;
    await deny(second,code,reason==="wrong-url"?url(87):url(second));
    if(["advanced","listed","wrong-stream"].includes(reason))assert.deepEqual(seen,["abort"]);
    else assert.deepEqual(seen,["abort",code]);
    level(reason==="listed"?83:89,reason==="wrong-stream");
    if(reason==="advanced"){
      assert.deepEqual(seen,["abort","abort"]);
      // No new buffer since the first rejection. A third failure must
      // reach the error handler even if the playlist later advances.
      await deny(89);
      assert.deepEqual(seen,["abort","abort",503]);
      assert.deepEqual(calls,[82,83,89]);
    }else{
      assert.deepEqual(seen,["abort",code]);
      assert.deepEqual(calls,[82,second]);
    }
    Loader.reset();
  }
});
