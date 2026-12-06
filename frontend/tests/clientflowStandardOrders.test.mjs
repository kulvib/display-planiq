import test from "node:test";
import assert from "node:assert/strict";
import {BASELINE_ID, BASELINE_VERSION, validateStandardBaselineResponse, eligibleOrderClients, prepareOrderTargets, validateOrderAvailability, validateManagedPreview, verifyOrderResult, orderClientReadiness, requireUnchangedOrderDestination, validateCompatibilityProjection, receiptStorageKey, pendingOrderLocator, readPendingOrder, rememberPendingOrder, clearPendingOrder} from "../src/pages/adminpages/clientflowStandardOrders.mjs";

const base = {
  phase:"standard_baseline",stable_release_id:BASELINE_ID,stable_version:BASELINE_VERSION,
  authorization_active:false, rollback_available:false,fresh_install_open:false,
  standard_order_review_available:true,client_inventory_complete:true,
  available_releases:[{release_id:BASELINE_ID,version:BASELINE_VERSION,status:"stable",deployment_authorized:false}],
  available_clients:[{id:3,name:"Viborg1",reported_version:"1.3.47"},{id:4,name:"Ny",reported_version:"1.4.0"},
    {id:5,name:"Ældre",reported_version:"1.3.46"},{id:7,name:"Test",reported_version:"1.3.47"}],
  active_deployments:[],active_deployments_complete:true,recent_deployments:[],waves:[],
};
test("standard baseline is a read-only inventory, not an authorization",()=>{
  assert.equal(validateStandardBaselineResponse(base),base);
  for(const delta of [{authorization_active:true},{rollback_available:true},{fresh_install_open:true},
    {stable_release_id:"other"},{client_inventory_complete:false},{available_releases:[]}]) {
    assert.throws(()=>validateStandardBaselineResponse({...base,...delta}));
  }
});
test("explicit compatible selection excludes active, unknown and wrong versions",()=>{
  assert.deepEqual(eligibleOrderClients(base).map(row=>row.id),[3,7]);
  assert.deepEqual(prepareOrderTargets(base,[7,3]),[
    {client_id:3,expected_source_version:"1.3.47"},{client_id:7,expected_source_version:"1.3.47"}]);
  for(const ids of [[3,3],[4],[5],[],[9]]) assert.throws(()=>prepareOrderTargets(base,ids));
  assert.deepEqual(eligibleOrderClients({...base,standard_order_review_available:false}),[]);
  assert.deepEqual(eligibleOrderClients({...base,active_deployments_complete:false}),[]);
});
test("order requires fresh exact authority and verifies every response",()=>{
  const authority={available:true,target_release_id:BASELINE_ID,target_version:BASELINE_VERSION,bundle_sha256:"a".repeat(64),revision:2,max_clients:25,rollback_available:false};
  assert.equal(validateOrderAvailability(authority),authority);
  for(const delta of [{available:false},{revision:0},{bundle_sha256:"bad"},{rollback_available:true}]) {
    assert.throws(()=>validateOrderAvailability({...authority,...delta}));
  }
  const targets=prepareOrderTargets(base,[3]);
  const result={target_release_id:BASELINE_ID,deployments:[{client_id:3,deployment_id:"07aba6a1-9454-4563-8ae3-4dd05c3d6bd4",state:"authorized"}]};
  assert.equal(verifyOrderResult(result,targets),result);
  assert.throws(()=>verifyOrderResult({...result,deployments:[]},targets));
  assert.throws(()=>verifyOrderResult({...result,deployments:[{...result.deployments[0],client_id:7}]},targets));
});

test("closed 1251 standard displays exact transition without any order authority",()=>{
  for(const pending of [true,false]){
    const closed={...base,stable_release_id:"clientflow-1.4.1-seq-1251",stable_version:"1.4.1",
      cutover_enabled:false,fleet_open:false,standard_order_review_available:false,
      successor_pilot_review_available:false,closed_standard_transition_pending:pending,revision:pending?2:3,
      available_releases:[{release_id:"clientflow-1.4.1-seq-1251",version:"1.4.1",status:"stable",deployment_authorized:false}],
      available_clients:[{id:3,name:"Viborg1",reported_version:"1.4.1"}]};
    assert.equal(validateStandardBaselineResponse(closed),closed);
    assert.deepEqual(eligibleOrderClients(closed),[]);
    assert.throws(()=>prepareOrderTargets(closed,[3]));
    for(const delta of [{fleet_open:true},{cutover_enabled:true},{fresh_install_open:true},
      {successor_pilot_review_available:true},{standard_order_review_available:true},
      {rollback_available:true},{revision:1},{closed_standard_transition_pending:!pending},
      {stable_version:"1.4.0"}]){
      assert.throws(()=>validateStandardBaselineResponse({...closed,...delta}));
    }
  }
});

test("managed orders use server-provided release metadata and support a 100+ client selection",()=>{
  const policy={review_available:true,target_release_id:"clientflow-1.4.9-seq-1259",
    target_version:"1.4.9",source_version:"1.4.0",revision:9,max_clients:200,max_concurrent:4};
  const status={...base,revision:9,managed_rollout:policy,
    available_clients:Array.from({length:120},(_,i)=>({id:i+1,name:"Client "+i,reported_version:"1.4.0"}))};
  assert.equal(validateStandardBaselineResponse(status),status);
  assert.equal(eligibleOrderClients(status,true).length,120);
  assert.equal(prepareOrderTargets(status,status.available_clients.map(row=>row.id),true).length,120);
  const authority={...policy,available:true,bundle_sha256:"a".repeat(64),rollback_available:false};
  assert.equal(validateOrderAvailability(authority,policy),authority);
  assert.throws(()=>validateOrderAvailability({...authority,target_release_id:BASELINE_ID},policy));
  assert.deepEqual(eligibleOrderClients({...status,managed_rollout:{...policy,review_available:false}},true),[]);
  const preview={...authority,client_id:7,organization_id:null};
  assert.equal(validateManagedPreview(preview,7,"1.4.0"),preview);
  assert.equal(validateManagedPreview({available:false,rollback_available:false},7,"1.4.0"),null);
  for(const delta of [{client_id:8},{organization_id:"7"},{source_version:"1.4.1"},{rollback_available:true}])
    assert.throws(()=>validateManagedPreview({...preview,...delta},7,"1.4.0"));
});


test("closed managed standard and multiple certified source versions remain non-authorizing",()=>{
  const policy={review_available:true,target_release_id:"clientflow-1.4.3-seq-1253",
    target_version:"1.4.3",source_version:"1.4.2",source_versions:["1.4.1","1.4.2"],
    revision:4,max_clients:200,max_concurrent:4};
  const status={...base,managed_catalog:true,stable_release_id:"clientflow-1.4.2-seq-1252",
    stable_version:"1.4.2",revision:4,cutover_enabled:false,fleet_open:false,
    standard_order_review_available:false,successor_pilot_review_available:false,managed_rollout:policy,
    available_releases:[{release_id:"clientflow-1.4.2-seq-1252",version:"1.4.2",status:"stable",deployment_authorized:false}],
    available_clients:[{id:7,name:"A",reported_version:"1.4.1"},{id:8,name:"B",reported_version:"1.4.2"},
      {id:9,name:"C",reported_version:"1.4.0"}]};
  assert.equal(validateStandardBaselineResponse(status),status);
  assert.deepEqual(prepareOrderTargets(status,[7,8],true),[
    {client_id:7,expected_source_version:"1.4.1"},{client_id:8,expected_source_version:"1.4.2"}]);
  assert.throws(()=>prepareOrderTargets(status,[9],true));
  assert.throws(()=>validateStandardBaselineResponse({...status,fresh_install_open:true}));
  const authority={...policy,available:true,bundle_sha256:"a".repeat(64),rollback_available:false};
  assert.equal(validateOrderAvailability(authority,policy),authority);
  assert.throws(()=>validateOrderAvailability({...authority,source_versions:["1.4.2"]},policy));
});


test("client readiness distinguishes closed authority, unknown source, unsupported direct transition and current target",()=>{
  const policy={review_available:false,target_release_id:"clientflow-1.4.5-seq-1255",
    target_version:"1.4.5",source_version:"1.4.4",source_versions:["1.4.4"],revision:5,max_clients:200,max_concurrent:4};
  const status={...base,managed_rollout:policy,available_clients:[
    {id:3,name:"Viborg1",reported_version:"1.4.4"},
    {id:4,name:"Older",reported_version:"1.4.2"},
    {id:5,name:"Unknown",reported_version:null},
    {id:6,name:"Target",reported_version:"1.4.5"},
    {id:7,name:"Active",reported_version:"1.4.4"},
  ],active_deployments:[{client_id:7}]};
  assert.deepEqual(orderClientReadiness(status,true).map(row=>row.readiness),
    ["authority_closed","source_not_certified","unknown_source","target_reported","active_operation"]);
  const open={...status,managed_rollout:{...policy,review_available:true}};
  assert.deepEqual(orderClientReadiness(open,true).filter(row=>row.readiness==="reviewable").map(row=>row.id),[3]);
  assert.deepEqual(eligibleOrderClients(open,true).map(row=>row.id),[3]);
  assert.ok(orderClientReadiness({...open,active_deployments_complete:false},true)
    .every(row=>row.readiness==="inventory_unverified"));
  assert.deepEqual(eligibleOrderClients(status,true),[]);
});

test("exact reviewed target is fenced independently from selection and revision",()=>{
  const authority={target_release_id:"clientflow-1.4.5-seq-1255",target_version:"1.4.5",revision:5};
  assert.doesNotThrow(()=>requireUnchangedOrderDestination(authority,authority.target_release_id,"1.4.5",5));
  assert.throws(()=>requireUnchangedOrderDestination(authority,"clientflow-1.4.6-seq-1256","1.4.5",5));
  assert.throws(()=>requireUnchangedOrderDestination(authority,authority.target_release_id,"1.4.6",5));
  assert.throws(()=>requireUnchangedOrderDestination(authority,authority.target_release_id,"1.4.5",6));
  assert.throws(()=>requireUnchangedOrderDestination(null,authority.target_release_id,"1.4.5",5));
});


test("certified direct sources are not bounded by the three retained TARs",()=>{
  const versions=["1.3.47","1.4.0","1.4.1","1.4.2","1.4.4"];
  const policy={review_available:true,target_release_id:"clientflow-1.4.5-seq-1255",
    target_version:"1.4.5",source_version:"1.4.4",source_versions:versions,revision:5,max_clients:200,max_concurrent:4};
  const status={...base,managed_rollout:policy,available_clients:versions.map((v,i)=>({id:i+1,name:"Synthetic "+i,reported_version:v}))};
  assert.equal(eligibleOrderClients(status,true).length,5);
  assert.throws(()=>eligibleOrderClients({...status,managed_rollout:{...policy,source_versions:[...versions,"1.4.5"]}},true));
  assert.throws(()=>eligibleOrderClients({...status,managed_rollout:{...policy,source_versions:[...versions,versions[0]]}},true));
  assert.throws(()=>eligibleOrderClients({...status,managed_rollout:{...policy,source_versions:Array.from({length:500},(_,i)=>"1.4."+i)}},true));
});


test("compatibility projection is display-only, exact and independent of retention",()=>{
  const versions=["1.3.47","1.4.0","1.4.1","1.4.2","1.4.4"];
  const policy={target_release_id:"clientflow-1.4.5-seq-1255",target_version:"1.4.5",
    source_version:"1.4.4",source_versions:versions,revision:5};
  const projection={target_release_id:policy.target_release_id,revision:5,
    deployment_authorized:false,requires_reboot:true,
    sources:versions.map((version,i)=>({version,release_id:"clientflow-"+version+"-seq-"+(1248+i),
      retained_in_registry:i===4}))};
  assert.equal(validateCompatibilityProjection(projection,policy),projection);
  for(const delta of [{deployment_authorized:true},{revision:4},{target_release_id:"wrong"},
    {requires_reboot:"true"},{sources:projection.sources.slice(1)},
    {sources:[...projection.sources.slice(1),projection.sources[1]]},
    {sources:[{...projection.sources[0],release_id:"wrong"},...projection.sources.slice(1)]},
    {sources:[{...projection.sources[0],retained_in_registry:"false"},...projection.sources.slice(1)]}])
    assert.throws(()=>validateCompatibilityProjection({...projection,...delta},policy));
});


test("durable order receipt must bind the exact request identity and every target",()=>{
  const requestId="c8fbb93e-d387-4f90-b2d7-36cb668d961e";
  const targets=prepareOrderTargets(base,[3]);
  const result={request_id:requestId,target_release_id:BASELINE_ID,
    deployments:[{client_id:3,deployment_id:"07aba6a1-9454-4563-8ae3-4dd05c3d6bd4",state:"authorized"}]};
  assert.equal(verifyOrderResult(result,targets,BASELINE_ID,requestId),result);
  assert.throws(()=>verifyOrderResult({...result,request_id:undefined},targets,BASELINE_ID,requestId));
  assert.throws(()=>verifyOrderResult({...result,request_id:"other"},targets,BASELINE_ID,requestId));
  assert.throws(()=>verifyOrderResult({...result,deployments:[]},targets,BASELINE_ID,requestId));
});


test("browser recovery locator is actor scoped, restart readable and contains no credentials",()=>{
  const values=new Map();
  const storage={getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
  const id="c8fbb93e-d387-4f90-b2d7-36cb668d961e";
  const locator=pendingOrderLocator(id,"clientflow-1.4.5-seq-1255",[{client_id:3,password:"not-stored",expected_source_version:"1.4.4"}]);
  assert.deepEqual(locator.targets,[{client_id:3}]);
  assert.equal(readPendingOrder(storage,1),null);
  rememberPendingOrder(storage,1,locator);
  assert.deepEqual(readPendingOrder(storage,1),locator);
  assert.equal(readPendingOrder(storage,2),null);
  assert.throws(()=>rememberPendingOrder(storage,1,locator));
  assert.equal(clearPendingOrder(storage,1,"other"),false);
  assert.deepEqual(readPendingOrder(storage,1),locator);
  assert.equal(clearPendingOrder(storage,1,id),true);
  assert.equal(readPendingOrder(storage,1),null);
  assert.throws(()=>receiptStorageKey(null));
  assert.throws(()=>pendingOrderLocator(id,locator.target_release_id,[{client_id:3},{client_id:3}]));
  values.set(receiptStorageKey(1),"invalid");
  assert.throws(()=>readPendingOrder(storage,1));
  assert.throws(()=>rememberPendingOrder({getItem:()=>null,setItem:()=>{}},1,locator));
});


test("receipt rejects malformed deployment identity even with matching request",()=>{
  const requestId="c8fbb93e-d387-4f90-b2d7-36cb668d961e";
  const targets=prepareOrderTargets(base,[3]);
  const result={request_id:requestId,target_release_id:BASELINE_ID,
    deployments:[{client_id:3,deployment_id:"-".repeat(36),state:"authorized"}]};
  assert.throws(()=>verifyOrderResult(result,targets,BASELINE_ID,requestId));
});


test("release blockers explain unavailable actions without granting authority", async()=>{
  const {updateBlockerMessage}=await import("../src/pages/adminpages/clientflowStandardOrders.mjs");
  const {rollbackBlockerMessage,validateRollbackBlockers}=await import("../src/pages/adminpages/clientflowSelectedRollback.mjs");
  assert.match(updateBlockerMessage({review_available:false,review_blocker:"transition_closed"},"old"),/releaseovergang er lukket/);
  assert.match(updateBlockerMessage({review_available:false,review_blocker:"standard_binding_pending"},"old"),/binding afventer/);
  assert.match(updateBlockerMessage({review_available:false,review_blocker:"no_newer_release"},"same"),/Ingen nyere release/);
  const closed={order_available:false,preferred_source:"server",order_blockers:["source_protocol_closed","exact_pair_not_reviewed"]};
  validateRollbackBlockers(closed);
  assert.match(rollbackBlockerMessage(closed),/Server-rollback er ikke frigivet/);
  assert.match(rollbackBlockerMessage(closed),/præcise overgang/);
  assert.match(rollbackBlockerMessage({...closed,preferred_source:"local"}),/Lokal rollback/);
  assert.match(rollbackBlockerMessage({order_blockers:["server_not_verified"]}),/Lokal kopi bruges ikke automatisk/);
  assert.throws(()=>validateRollbackBlockers({...closed,order_available:true}));
  assert.throws(()=>validateRollbackBlockers({...closed,order_blockers:[]}));
  assert.throws(()=>validateRollbackBlockers({...closed,order_blockers:["unknown"]}));
  validateRollbackBlockers({order_available:true,order_blockers:[]});
  validateRollbackBlockers({order_available:false});
});


test("invalid organization metadata fails before the selection UI renders",()=>{
  for(const delta of [{organization_id:"31"},{organization_id:0},{organization_id:-1},
    {organization_id:1.5},{organization_name:42}]){
    const status={...base,available_clients:[{...base.available_clients[0],...delta}]};
    assert.throws(()=>validateStandardBaselineResponse(status),/Ugyldig klientoversigt/);
  }
  for(const delta of [{organization_id:null},{organization_id:31,organization_name:"Org A"}]){
    const status={...base,available_clients:[{...base.available_clients[0],...delta}]};
    assert.equal(validateStandardBaselineResponse(status),status);
  }
});
