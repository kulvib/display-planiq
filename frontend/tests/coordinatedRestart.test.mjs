import test from "node:test";
import assert from "node:assert/strict";
import {captureRestartFrame} from "../src/qualification/coordinatedRestart.mjs";
import {rememberLivestreamFrame} from "../src/pages/clientdetailspage/livestreamBrowserTiming.mjs";

test("worker reads exact final decoded dimensions without changing production preview",()=>{
  for (const [width,height] of [[320,180],[1920,1080],[2560,1080],[1080,2560],[3840,2160]]) {
    const video={videoWidth:width,videoHeight:height,readyState:2};
    const draws=[];
    const doc={createElement(type){
      assert.equal(type,"canvas");
      return {getContext:()=>({drawImage:(...args)=>draws.push(args)})};
    }};
    const frame=captureRestartFrame(video,doc);
    assert.deepEqual([frame.width,frame.height],[width,height]);
    assert.deepEqual(draws,[[video,0,0,width,height]]);
    const ordinary=rememberLivestreamFrame(video,null,doc);
    assert.ok(Math.max(ordinary.width,ordinary.height)<=1920);
  }
});

test("no substitute on missing current frame or excessive allocation",()=>{
  const doc={createElement:()=>assert.fail("no allocation")};
  for (const [videoWidth,videoHeight,readyState] of [[1920,1080,1],[0,16,2],[8193,16,3],[8192,4097,4]]) {
    assert.equal(captureRestartFrame({videoWidth,videoHeight,readyState},doc),null);
  }
  const video={videoWidth:2560,videoHeight:1080,readyState:3};
  for (const context of [null,{drawImage(){throw Error("unavailable");}}]) {
    assert.equal(captureRestartFrame(video,{createElement:()=>({getContext:()=>context})}),null);
  }
});
