import test from "node:test";
import assert from "node:assert/strict";
import {generateKeyPairSync, verify} from "node:crypto";
import {createServer} from "node:http";
import {canonical} from "../scripts/machineBrowserIdentity.mjs";
import {signedReadProof, expectedValues, verifyReadPair, expectedHistory, waitForMachineBrowserTarget} from "../scripts/runMachineBrowserRead.mjs";
import {validateReadProof, validateReadProjection, MACHINE_READ_URL, finishRejectedRead, automaticRefreshDelayMs, AUTO_REFRESH_MS, MAX_AUTO_REFRESH_MS} from "../src/qualification/machineBrowserReadContract.mjs";

import {scope,sample} from "./fixtures/machineBrowserFixture.mjs";

const lease={id:"d".repeat(64),expires_at:Math.floor(Date.now()/1000)+120,max_reads:2};

test("actual read proof binds exact operation, scope, lease and sequence",()=>{
  const {privateKey,publicKey}=generateKeyPairSync("ed25519");
  const proof=signedReadProof({scope,lease,privateKey},1);
  assert.deepEqual(Object.keys(proof).sort(),["lease_id","sequence","signature"]);
  const bytes=Buffer.from("clientflow/machine-browser-read/v1\0"+canonical({scope,lease,sequence:1,
    operation:"read_administration"}),"ascii");
  assert.ok(verify(null,bytes,publicKey,Buffer.from(proof.signature,"hex")));
  assert.throws(()=>signedReadProof({scope,lease,privateKey},3));
  assert.throws(()=>validateReadProof({...proof,client_id:3}));
  assert.throws(()=>validateReadProof({...proof,operation:"update"}));
  assert.equal(MACHINE_READ_URL,"https://api.display.planiq.dk/api/clientflow/internal/live-qualification-runner/read-administration");
});

test("automatic refresh respects durable full-status cadence, not presence heartbeat",()=>{
  const first=(age)=>sample(1,{
    sampledAt:"2026-12-18T16:17:01.000Z",
    statusAt:new Date(Date.parse("2026-12-18T16:17:01.000Z")-age).toISOString(),
  });
  assert.equal(automaticRefreshDelayMs(first(0)),MAX_AUTO_REFRESH_MS);
  assert.equal(automaticRefreshDelayMs(first(25000)),45000);
  assert.equal(automaticRefreshDelayMs(first(55000)),AUTO_REFRESH_MS);
  assert.equal(automaticRefreshDelayMs(first(70000)),AUTO_REFRESH_MS);
  assert.throws(()=>automaticRefreshDelayMs(first(-1)));
  assert.throws(()=>automaticRefreshDelayMs({...first(0),sampled_at:"invalid"}));
  assert.throws(()=>automaticRefreshDelayMs(sample(2)));
});

test("restricted projection uses actual update and fleet presentation policy",()=>{
  const value=validateReadProjection(sample(),1);
  const expected=expectedValues(value);
  assert.equal(expected.values.ubuntu_inventory,"Ingen opdateringer");
  assert.equal(expected.values.firmware_inventory,"0 firmwareopdateringer (lokal metadata)");
  assert.deepEqual(expected.row,["test","1.4.15","Nyere end standard","Ingen aktiv"]);
  assert.equal(expected.values.service_browser_guard_status,"active");
  assert.equal(expected.levels.service_browser_guard_status,"ok");
  assert.equal(expected.values.client_version,"v1.4.15");
  assert.equal(expected.values.uptime,"2 min. 0 sek.");
  assert.equal(expected.values.fullscreen,"Ja");
  assert.equal(expected.values.ntp_enabled,"Ja");
  assert.equal(expected.values.ntp_synchronized,"Ja");
  assert.equal(expected.refreshInterval,"60");
  assert.equal(expected.releaseValues["fleet-count"],"2 klienter");
  for(const field of ["active_updates_count","active_rollbacks_count","pending_recoveries_count"]){
    const active=sample();active.projection.release[field]=1;
    assert.throws(()=>validateReadProjection(active,1));
  }
  const changed=sample(2);changed.projection.release.surface_sha256="d".repeat(64);
  assert.throws(()=>verifyReadPair(value,changed,scope));
  assert.ok(verifyReadPair(value,sample(2),scope));
  const stale=sample(2);stale.projection.control.presence.status.status_reported_at=value.projection.control.presence.status.status_reported_at;
  assert.throws(()=>verifyReadPair(value,stale,scope));
  const stopped=sample();stopped.projection.control.diagnostics.services.service_browser_guard_status="inactive";
  assert.throws(()=>validateReadProjection(stopped,1));
  const bad=sample(2);bad.scope.epoch="e".repeat(64);
  assert.throws(()=>verifyReadPair(value,bad,scope));
  assert.throws(()=>verifyReadPair(value,{...sample(2),sampled_at:value.sampled_at},scope));
  assert.throws(()=>validateReadProjection({...value,promotion_authorized:true},1));
  assert.throws(()=>validateReadProjection({...value,projection:{...value.projection,other_client:{}}},1));
  const extra=sample();extra.projection.control.kiosk_url="not-exported";
  assert.throws(()=>validateReadProjection(extra,1));
});


test("machine order history binds both actual rollback sources and every rendered detail",()=>{
  const value=sample(), rendered=expectedHistory(value);
  assert.equal(rendered.length,5);
  assert.ok(rendered[1].labels.includes("Kilde: Lokal klient"));
  assert.ok(rendered[3].labels.includes("Kilde: Server"));
  assert.ok(rendered[0].detail.startsWith("Deployment-ID: "));
  for (const change of [
    x=>x.projection.release.history.updates[0].client_id=4,
    x=>x.projection.release.history.updates[0].state="failed",
    x=>x.projection.release.history.rollbacks[1].installation_source="server",
    x=>x.projection.release.history.rollbacks[0].observed_release_id=scope.release_id,
    x=>x.projection.release.history.rollbacks[0].completed_at="2026-12-12T11:30:00Z",
    x=>x.projection.release.history.updates[0].actor_user_id=7,
  ]) {
    const bad=sample();change(bad);
    assert.throws(()=>validateReadProjection(bad,1));
  }
  const changed=sample(2);changed.projection.release.history_sha256="e".repeat(64);
  assert.throws(()=>verifyReadPair(value,changed,scope));
});


test("shared Control Room observation preserves exact public values and read-only configuration",()=>{
  const value=sample();
  const control=value.projection.control;
  control.ubuntu_update_inventory.update_count=4;
  control.firmware.update_count=2;
  control.firmware.update_available=true;
  control.browser_refresh_interval_sec=900;
  control.diagnostics.uptime="3723";
  const expected=expectedValues(validateReadProjection(value,1));
  assert.equal(expected.values.ubuntu_inventory,"4 pakker klar");
  assert.equal(expected.values.firmware_inventory,"2 firmwareopdateringer klar");
  assert.equal(expected.levels.ubuntu_inventory,"warn");
  assert.equal(expected.levels.firmware_inventory,"warn");
  assert.equal(expected.values.uptime,"1 t. 2 min.");
  assert.equal(expected.refreshInterval,"900");
  assert.ok(!Object.hasOwn(expected.values,"kiosk_url"));
  assert.ok(!Object.hasOwn(expected.values,"active_network_ip"));
});

async function localProbeServer(t,handler){
  const server=createServer(handler);
  await new Promise((resolve,reject)=>{
    server.once("error",reject);
    server.listen(0,"127.0.0.1",resolve);
  });
  t.after(()=>new Promise(resolve=>{server.close(resolve);server.closeAllConnections();}));
  return server.address().port;
}

test("Chromium discovery retries a timed-out loopback startup request only",async t=>{
  let requests=0;
  const target={type:"page",url:"about:blank",webSocketDebuggerUrl:"ws://127.0.0.1:1234/devtools/page/test"};
  const port=await localProbeServer(t,(req,res)=>{
    assert.equal(req.url,"/json/list");
    if(++requests===1)return;
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify([target]));
  });
  assert.deepEqual(await waitForMachineBrowserTarget(port,()=>true,{timeoutMs:3000,requestTimeoutMs:100}),target);
  assert.equal(requests,2);
});

test("Chromium discovery fails closed on malformed HTTP status and dead process",async t=>{
  let requests=0;
  const port=await localProbeServer(t,(_req,res)=>{requests++;res.writeHead(503);res.end();});
  await assert.rejects(waitForMachineBrowserTarget(port,()=>true),/Unexpected Chromium target-list HTTP status: 503/);
  assert.equal(requests,1);
  await assert.rejects(waitForMachineBrowserTarget(port,()=>false),/Chromium exited during target discovery/);
  assert.equal(requests,1);
});

test("Chromium discovery has a bounded missing-target deadline",async t=>{
  const port=await localProbeServer(t,(_req,res)=>{res.writeHead(200);res.end("[]");});
  await assert.rejects(waitForMachineBrowserTarget(port,()=>true,{timeoutMs:400,requestTimeoutMs:100}),
    /Chromium target discovery deadline exceeded/);
});

test("rejected browser read consumes bounded body and preserves exact status policy",async()=>{
  for(const [status,phase] of [[409,"pending"],[429,"pending"],[403,"denied"],[500,"denied"]]){
    const response=new Response('{"detail":"not evidence"}',{status});
    assert.equal(await finishRejectedRead(response),phase);
    assert.equal(response.bodyUsed,true);
  }
  assert.equal(await finishRejectedRead(new Response(null,{status:409})),"pending");
  await assert.rejects(finishRejectedRead(new Response("success")),/Expected rejected browser read/);
});

test("rejected browser read fails closed on oversized or interrupted body",async()=>{
  let canceled=false;
  const stream=new ReadableStream({start(controller){controller.enqueue(new Uint8Array(16385));},
    cancel(){canceled=true;}});
  await assert.rejects(finishRejectedRead(new Response(stream,{status:409})),/exceeds limit/);
  assert.equal(canceled,true);
  const interrupted=new ReadableStream({start(controller){controller.error(Error("interrupted"));}});
  await assert.rejects(finishRejectedRead(new Response(interrupted,{status:429})),/interrupted/);
});
