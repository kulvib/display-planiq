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
