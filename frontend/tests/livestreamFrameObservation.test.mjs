import test from "node:test";
import assert from "node:assert/strict";
import {bindLivestreamFrameObservation} from "../src/pages/clientdetailspage/livestreamFrameObservation.mjs";

function setup(options = {}) {
  const video = new EventTarget(), doc = new EventTarget(), pending = new Map(), values = [];
  let next = 0;
  Object.assign(video,{paused:false,seeking:false,readyState:4,videoWidth:1920,videoHeight:1080,
    requestVideoFrameCallback:fn=>{pending.set(++next,fn);return next;},
    cancelVideoFrameCallback:id=>pending.delete(id)});
  doc.visibilityState="visible";
  const obs=bindLivestreamFrameObservation(video,{documentRef:doc,onObservation:x=>values.push(x),...options});
  function frame(mediaTime,presentedFrames,extra={}) {
    assert.equal(pending.size,1);
    const [id,cb]=pending.entries().next().value;
    pending.delete(id);
    cb(0,{width:1920,height:1080,mediaTime,presentedFrames,...extra});
  }
  return {video,doc,pending,values,obs,frame};
}

test("actual callbacks, not playing or metadata, provide geometry and progression",()=>{
  const {video,obs,frame,values}=setup();
  video.dispatchEvent(new Event("playing"));
  video.dispatchEvent(new Event("loadedmetadata"));
  assert.equal(obs.snapshot(),null);
  frame(1,1);
  assert.deepEqual(obs.snapshot(),{width:1920,height:1080,mediaWidth:1920,mediaHeight:1080,progressed:false});
  frame(1.1,2);
  assert.equal(obs.snapshot().progressed,true);
  frame(1.2,3);
  assert.equal(values.length,2);
  video.videoWidth=1080;video.videoHeight=1920;
  frame(2,4,{width:1080,height:1920});
  assert.equal(obs.snapshot().width,1080);
  assert.equal(obs.snapshot().progressed,false);
  frame(2.1,5,{width:1080,height:1920});
  assert.equal(obs.snapshot().progressed,true);
  obs.dispose();
});

test("hidden, seeking, pause and source replacement fence old callbacks",()=>{
  const {video,doc,pending,obs,frame}=setup();
  frame(1,1);frame(2,2);
  const stale=pending.values().next().value;
  doc.visibilityState="hidden";doc.dispatchEvent(new Event("visibilitychange"));
  assert.equal(obs.snapshot(),null);assert.equal(pending.size,0);
  stale(0,{width:1920,height:1080,mediaTime:3,presentedFrames:3});
  assert.equal(obs.snapshot(),null);assert.equal(pending.size,0);
  doc.visibilityState="visible";doc.dispatchEvent(new Event("visibilitychange"));
  frame(5,5);assert.equal(obs.snapshot().progressed,false);
  frame(6,6);assert.equal(obs.snapshot().progressed,true);
  for(const event of ["seeking","pause","emptied"]){
    video.dispatchEvent(new Event(event));assert.equal(obs.snapshot(),null);
    frame(7,7);assert.equal(obs.snapshot().progressed,false);
  }
  obs.dispose();assert.equal(pending.size,0);
  doc.dispatchEvent(new Event("visibilitychange"));assert.equal(pending.size,0);
});

test("invalid metadata and unsupported video never synthesize observation",()=>{
  const {obs,frame,video}=setup();
  frame(0,0);frame(1,1,{width:0});frame(NaN,2);
  video.paused=true;frame(2,2);
  assert.equal(obs.snapshot(),null);obs.dispose();
  const doc=new EventTarget();doc.visibilityState="visible";
  const fallback=bindLivestreamFrameObservation(new EventTarget(),{documentRef:doc});
  assert.equal(fallback.snapshot(),null);fallback.dispose();
});

test("fresh progression expires without advancing frames and cleanup cancels the sole timer",()=>{
  let now=0, next=0;
  const timers=new Map();
  const scheduleTimeout=(fn,ms)=>{timers.set(++next,{fn,at:now+ms});return next;};
  const cancelTimeout=id=>timers.delete(id);
  const tick=target=>{
    while(true){
      const due=[...timers.entries()].sort((a,b)=>a[1].at-b[1].at)[0];
      if(!due || due[1].at>target)break;
      now=due[1].at;timers.delete(due[0]);due[1].fn();
    }
    now=target;
  };
  const {obs,frame,video}=setup({maxFrameAgeMs:5000,clock:()=>now,scheduleTimeout,cancelTimeout});
  frame(1,1);frame(2,2);
  assert.equal(obs.snapshot().progressed,true);
  tick(4000);frame(3,3);
  assert.equal(timers.size,1);
  tick(5000);assert.equal(obs.snapshot().progressed,true);
  frame(3,3); // repeated callback does not renew freshness
  tick(9000);assert.equal(obs.snapshot(),null);
  frame(4,4);assert.equal(obs.snapshot().progressed,false);
  frame(5,5);assert.equal(obs.snapshot().progressed,true);
  video.dispatchEvent(new Event("pause"));assert.equal(timers.size,0);
  frame(6,6);frame(7,7);assert.equal(timers.size,1);
  obs.dispose();assert.equal(timers.size,0);
});
