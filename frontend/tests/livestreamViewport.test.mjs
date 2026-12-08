import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
import {test} from "node:test";
import {calculateLivestreamViewport,validLivestreamMode,toggleLivestreamFullscreen,ZOOM_LEVELS}
  from "../src/pages/clientdetailspage/livestreamViewport.mjs";
const window={};
vm.runInNewContext(readFileSync(new URL("../public/native-rdp/viewport-fit.js",import.meta.url),"utf8"),{window});
test("Livestream geometry matches native RDP for portrait, ultrawide, small and 4K",()=>{
  for(const [w,h] of [[2560,1080],[1080,1920],[640,480],[3840,2160]])
    for(const [vw,vh] of [[1280,720],[375,667],[5120,2880]])
      for(const [mode,zoom] of [["fit",100],["native",100],...ZOOM_LEVELS.map(p=>["zoom",p])]) {
        const a=calculateLivestreamViewport(w,h,vw,vh,mode,zoom);
        const b=window.PlanIQNativeRdpViewport.calculateFit(w,h,vw,vh,mode,zoom);
        assert.deepEqual(a,{width:b.width,height:b.height});
      }
});
test("unobserved or malformed geometry cannot generate a zoom",()=>{
  for(const v of [0,1,-1,NaN,Infinity,32769])
    assert.equal(calculateLivestreamViewport(v,1080,1280,720),null);
  for(const zoom of [0,24,201,NaN,50.5,"100"]){
    assert.equal(validLivestreamMode("zoom",zoom),false);
    assert.equal(calculateLivestreamViewport(2560,1080,1280,720,"zoom",zoom),null);
  }
  assert.equal(calculateLivestreamViewport(2560,1080,0,720),null);
  assert.deepEqual(calculateLivestreamViewport(640,480,1280,720),{width:640,height:480});
});
test("fullscreen prefers element controls and exits without touching video",async()=>{
  const calls=[];
  const container={requestFullscreen:async()=>calls.push("element")};
  const video={webkitEnterFullscreen:()=>calls.push("native")};
  const doc={fullscreenEnabled:true,exitFullscreen:async()=>calls.push("exit")};
  assert.equal(await toggleLivestreamFullscreen(container,video,doc),true);
  doc.fullscreenElement=container;
  assert.equal(await toggleLivestreamFullscreen(container,video,doc),true);
  assert.deepEqual(calls,["element","exit"]);
  assert.equal(await toggleLivestreamFullscreen({},video,{fullscreenEnabled:false}),true);
  assert.deepEqual(calls,["element","exit","native"]);
  assert.equal(await toggleLivestreamFullscreen({},null,{}),false);
});
test("both real Livestream pages use the same presentation component",()=>{
  for(const name of ["clientdetailspage/ClientDetailsLivestreamSection.jsx","adminpages/LivestreamOverview.jsx"]){
    const src=readFileSync(new URL("../src/pages/"+name,import.meta.url),"utf8");
    assert.match(src,/<LivestreamFullscreenViewport/);
    assert.match(src,/<\/LivestreamFullscreenViewport>/);
    assert.match(src,/toggleLivestreamFullscreen\(/);
  }
});

test("prefixed Safari element fullscreen retains custom controls and exits",async()=>{
  const calls=[];
  const container={webkitRequestFullscreen:()=>calls.push("webkit-enter")};
  const video={webkitEnterFullscreen:()=>calls.push("native")};
  const doc={webkitFullscreenEnabled:true,webkitExitFullscreen:()=>calls.push("webkit-exit")};
  assert.equal(await toggleLivestreamFullscreen(container,video,doc),true);
  doc.webkitFullscreenElement=container;
  assert.equal(await toggleLivestreamFullscreen(container,video,doc),true);
  assert.deepEqual(calls,["webkit-enter","webkit-exit"]);
});
test("native-only iPhone fallback remains reachable when element fullscreen is unavailable",async()=>{
  const calls=[];
  const container={requestFullscreen:async()=>calls.push("disabled-standard"),
    webkitRequestFullscreen:()=>calls.push("disabled-prefixed")};
  const video={webkitEnterFullscreen:()=>calls.push("native")};
  assert.equal(await toggleLivestreamFullscreen(container,video,{
    fullscreenEnabled:false,webkitFullscreenEnabled:false}),true);
  assert.deepEqual(calls,["native"]);
});
test("rejected element fullscreen reports failure instead of silently changing mode",async()=>{
  const container={requestFullscreen:async()=>{throw new Error("denied");}};
  const video={webkitEnterFullscreen:()=>assert.fail("Unexpected native fallback")};
  await assert.rejects(toggleLivestreamFullscreen(container,video,{fullscreenEnabled:true}),/denied/);
});

test("shared element fullscreen status occupies layout space without covering the fitted video",()=>{
  const viewport=readFileSync(new URL("../src/pages/clientdetailspage/LivestreamFullscreenViewport.jsx",import.meta.url),"utf8");
  assert.match(viewport,/fullscreen && statusMeta && <Stack/);
  assert.match(viewport,/data-testid="livestream-fullscreen-status"/);
  assert.ok(viewport.indexOf('data-testid="livestream-fullscreen-status"')<viewport.indexOf('data-testid="livestream-zoom-viewport"'));
  for(const name of ["clientdetailspage/ClientDetailsLivestreamSection.jsx","adminpages/LivestreamOverview.jsx"]){
    const src=readFileSync(new URL("../src/pages/"+name,import.meta.url),"utf8");
    assert.match(src,/statusMeta=\{/);
    assert.match(src,/maxFrameAgeMs: LIVE_FRAME_MAX_AGE_MS/);
  }
});
