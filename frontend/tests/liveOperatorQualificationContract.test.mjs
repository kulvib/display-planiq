import test from "node:test";
import assert from "node:assert/strict";
import {parseLiveArguments,exactApiRead,advancingVideo,sameRdp,liveReport}
  from "../scripts/liveOperatorQualificationContract.mjs";
const args=["--origin","https://display.example","--api-origin","https://api.example",
  "--client","3","--commit","a".repeat(40),"--chrome","/usr/bin/chromium"];
test("live runner requires explicit exact origins, client, commit and executable",()=>{
  assert.equal(parseLiveArguments(args).clientId,3);
  for(const [index,value] of [[1,"http://display.example"],[1,"https://user@display.example"],
    [1,"https://display.example/other"],[3,"https://api.example?x=y"],[5,"0"],
    [7,"a".repeat(12)],[9,"chrome"]]){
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
test("video requires actual media clock progress and same native geometry",()=>{
  const first={ready:true,time:10,width:1920,height:1080};
  assert.equal(advancingVideo(first,{...first,time:11}),true);
  for(const last of [{...first},{...first,time:11,ready:false},{...first,time:11,width:0},
    {...first,time:11,width:1280},null])assert.equal(advancingVideo(first,last),false);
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
  const report=liveReport({clientId:3,commit:"a".repeat(40),observations});
  assert.equal(report.physical_qualification,false);
  assert.equal(report.server_installation_binding_verified,false);
  assert.equal(report.promotion_authorized,false);
  assert.equal(report.deployment_authorized,false);
  observations.rd_connection=false;
  assert.throws(()=>liveReport({clientId:3,commit:"a".repeat(40),observations}));
});
