import test from "node:test";
import assert from "node:assert/strict";
import {eligibleQualificationClients, validateQualificationPreview, verifyQualificationOrder} from "../src/pages/adminpages/clientflowQualification.mjs";

const source={target_release_id:"clientflow-1.4.2-seq-1252",target_version:"1.4.2",target_release_sequence:1252,bundle_sha256:"a".repeat(64),bundle_size:200,release_candidate_sha256:"c".repeat(64),source_commit:"d".repeat(40),release_approval_reference:"source"};
const target={...source,target_release_id:"clientflow-1.4.3-seq-1253",target_version:"1.4.3",target_release_sequence:1253,bundle_sha256:"b".repeat(64),release_approval_reference:"target"};
const client={id:19,name:"Test",organization_id:7,reported_version:"1.4.2"};
const status={qualification_review_available:true,managed_rollout:{review_available:false,target_version:source.target_version,target_release_id:source.target_release_id},client_inventory_complete:true,active_deployments_complete:true,active_deployments:[],available_clients:[client],revision:3};
const preview={available:true,client_id:19,organization_id:7,source,target,revision:3,window_seconds:1800,ordinary_rollout_authorized:false};

test("qualification cannot select a client when ordinary rollout is open or inventory is incomplete",()=>{
  assert.deepEqual(eligibleQualificationClients(status),[client]);
  for(const delta of [{qualification_review_available:false},{active_deployments:[{client_id:20}]},{active_deployments_complete:false},{managed_rollout:{...status.managed_rollout,review_available:true}}])
    assert.deepEqual(eligibleQualificationClients({...status,...delta}),[]);
});
test("qualification preview and prepared order bind exact identities",()=>{
  assert.equal(validateQualificationPreview(preview,status,client),preview);
  for(const delta of [{organization_id:8},{revision:4},{ordinary_rollout_authorized:true},{target:{...target,bundle_sha256:"invalid"}},{source:target}])
    assert.throws(()=>validateQualificationPreview({...preview,...delta},status,client));
  const result={client_id:19,source,target,window_seconds:1800,ordinary_rollout_authorized:false,awaiting_client_arm:true,deployment_id:"a1234567-abcd-1234-abcd-123456789abc"};
  assert.equal(verifyQualificationOrder(result,preview),result);
  for(const delta of [{awaiting_client_arm:false},{target:{...target,bundle_sha256:"e".repeat(64)}},{client_id:20}])
    assert.throws(()=>verifyQualificationOrder({...result,...delta},preview));
});


test("incoming qualification selects only designated predecessor and exact same candidate",()=>{
  const other={...client,id:20};
  const s={...status,stable_release_id:source.target_release_id,stable_version:source.target_version,
    managed_rollout:{review_available:false,target_version:target.target_version,target_release_id:target.target_release_id},
    available_clients:[client,other,{...client,id:21,reported_version:target.target_version}],
    qualification_scope:{mode:"incoming",client_id:19,source_release_id:source.target_release_id,
      source_version:source.target_version,target_release_id:target.target_release_id,
      target_version:target.target_version,revision:3}};
  assert.deepEqual(eligibleQualificationClients(s),[client]);
  assert.equal(validateQualificationPreview(preview,s,client),preview);
  assert.throws(()=>validateQualificationPreview({...preview,client_id:20},s,other));
  assert.throws(()=>validateQualificationPreview({...preview,target:{...target,target_release_id:"clientflow-1.4.4-seq-1254",
    target_version:"1.4.4",target_release_sequence:1254}},s,client));
  for (const delta of [{client_id:0},{mode:"other"},{revision:4},{source_version:target.target_version},{target_release_id:source.target_release_id}])
    assert.deepEqual(eligibleQualificationClients({...s,qualification_scope:{...s.qualification_scope,...delta}}),[]);
});
