import test from "node:test";
import assert from "node:assert/strict";
import {frameObservation, frameObservationText} from "../src/pages/clientdetailspage/remotedesktop/remoteDesktopFrameFreshness.mjs";

test("cached frame age continues across repeated relays",()=>{
  const first=frameObservation({sample_kind:"cached",sample_age_ms:5000},100);
  assert.equal(frameObservationText(first,1100),"cacheframe · mindst 6s gammel");
  const second=frameObservation({sample_kind:"cached",sample_age_ms:6000},1100);
  assert.equal(frameObservationText(second,1100),"cacheframe · mindst 6s gammel");
  assert.equal(frameObservationText(second,4100),"cacheframe · mindst 9s gammel");
});
test("new samples and legacy clients are explicitly distinct",()=>{
  assert.equal(frameObservationText(frameObservation({sample_kind:"new",sample_age_ms:200},100),100),
    "frame · mindst 0s gammel");
  for(const payload of [{},{sample_kind:"new"},{sample_kind:"cached",sample_age_ms:-1},
      {sample_kind:"new",sample_age_ms:"0"},{sample_kind:"forged",sample_age_ms:0}]){
    const value=frameObservation(payload,100);
    assert.equal(value.kind,"unknown");
    assert.equal(frameObservationText(value,1100),"frame modtaget 1s siden · optagelsestid ukendt");
  }
  assert.equal(frameObservationText(null,0),"");
});
