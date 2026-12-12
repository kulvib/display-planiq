import test from "node:test";
import assert from "node:assert/strict";
import {generateKeyPairSync, verify} from "node:crypto";
import {canonical} from "../scripts/machineBrowserIdentity.mjs";
import {signedReadProof, expectedValues, verifyReadPair} from "../scripts/runMachineBrowserRead.mjs";
import {validateReadProof, validateReadProjection, MACHINE_READ_URL} from "../src/qualification/machineBrowserReadContract.mjs";

const scope={runtime_commit:"a".repeat(40),source_commit:"b".repeat(40),release_id:"clientflow-1.4.15-seq-1265",
  client_id:3,epoch:"c".repeat(64)};
const lease={id:"d".repeat(64),expires_at:Math.floor(Date.now()/1000)+120,max_reads:2};
function sample(sequence=1) {
  return {schema_version:2,scope:{...scope},sequence,sampled_at:sequence===1?"2026-12-12T12:00:01Z":"2026-12-12T12:00:22Z",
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
      version_reported_at:"2026-12-12T12:00:00Z"}}}};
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
  assert.equal(expected.values.service_browser_guard_status,"Aktiv");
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
