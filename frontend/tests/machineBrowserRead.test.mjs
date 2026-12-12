import test from "node:test";
import assert from "node:assert/strict";
import {generateKeyPairSync, verify} from "node:crypto";
import {canonical} from "../scripts/machineBrowserIdentity.mjs";
import {signedReadProof, expectedValues, verifyReadPair, expectedHistory} from "../scripts/runMachineBrowserRead.mjs";
import {validateReadProof, validateReadProjection, MACHINE_READ_URL} from "../src/qualification/machineBrowserReadContract.mjs";

const scope={runtime_commit:"a".repeat(40),source_commit:"b".repeat(40),release_id:"clientflow-1.4.15-seq-1265",
  client_id:3,epoch:"c".repeat(64)};
const lease={id:"d".repeat(64),expires_at:Math.floor(Date.now()/1000)+120,max_reads:2};
function history() {
  const stamp = minute => "2026-12-12T11:"+String(minute).padStart(2,"0")+":00Z";
  const updates = [0,10,20].map((minute,i)=>({id:"00000000-0000-4000-8000-00000000000"+i,
    client_id:3,client_name:"test",target_release_id:scope.release_id,target_version:"1.4.15",
    state:"succeeded",observed_release_id:scope.release_id,requested_at:stamp(minute),
    completed_at:stamp(minute+1),state_updated_at:stamp(minute+1)}));
  const rollbacks = ["server","local"].map((kind,i)=>({operation_id:"11111111-1111-4111-8111-11111111111"+i,
    client_id:3,client_name:"test",source_release_id:scope.release_id,
    target_release_id:"clientflow-1.4."+(14-i)+"-seq-"+(1264-i),installation_source:kind,state:"succeeded",
    observed_release_id:"clientflow-1.4."+(14-i)+"-seq-"+(1264-i),completed_at:stamp(5+10*i)}));
  return {updates,rollbacks};
}
function sample(sequence=1) {
  return {schema_version:4,scope:{...scope},sequence,sampled_at:sequence===1?"2026-12-12T12:00:01Z":"2026-12-12T12:00:22Z",
    browser_qualification:false,deployment_authorized:false,promotion_authorized:false,
    projection:{control:{client_id:3,client_version:"1.4.15",ubuntu_version:"26.04",network_status:"ok",
      network_has_connection:true,browser_fullscreen:"fullscreen",system_timezone:"Europe/Copenhagen",
      ntp_enabled:true,ntp_synchronized:true,browser_refresh_interval_sec:60,
      presence:{is_online:true,system:{is_online:true},status:{reported_at:"2026-12-12T12:00:00Z",
        status_reported_at:sequence===1?"2026-12-12T12:00:00Z":"2026-12-12T12:00:15Z"}},
      diagnostics:{uptime:"120",updated_at:"2026-12-12T12:00:00Z",client_time_utc:"2026-12-12T12:00:00Z",
        services:{service_clientflow_status:"active",service_browser_guard_status:"active",
          service_remote_terminal_status:"active",service_remote_desktop_status:"active"}},
      ubuntu_update_inventory:{state:"known",error:null,update_count:0},
      firmware:{supported:true,error:null,stale:false,update_count:0,update_available:false}},
    release:{stable_version:"1.4.14",revision:9,client:{id:3,name:"test",reported_version:"1.4.15",
      version_reported_at:"2026-12-12T12:00:00Z"},history_sha256:"f".repeat(64),history:history(),
      surface_sha256:"e".repeat(64),fleet_count:2,active_updates_count:0,active_rollbacks_count:0,pending_recoveries_count:0}}};
}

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
