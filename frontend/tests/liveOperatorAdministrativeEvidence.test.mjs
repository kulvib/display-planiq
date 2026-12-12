import test from "node:test";
import assert from "node:assert/strict";
import {controlProjection,newerControl,diagnosticsProjection,releaseProjection,sameRelease,
  ADMIN_OBSERVATIONS,assertAdministrativeObservations} from "../scripts/liveOperatorAdministrativeEvidence.mjs";

function client(){
  return {client_id:3,client_version:"1.4.14",ubuntu_version:"26.04",browser_fullscreen:"fullscreen",
    system_timezone:"Europe/Copenhagen",ntp_enabled:true,ntp_synchronized:true,
    diagnostics_updated_at:"2026-12-12T11:59:59Z",client_time_utc:"2026-12-12T11:59:59Z",
    network_status:"ok",network_has_connection:true,active_network_type:"LAN",
    active_network_ip:"192.0.2.3",active_network_interface:"fixture0",
    kiosk_url:"https://synthetic.invalid",browser_refresh_interval_sec:900,
    service_clientflow_status:"active",service_browser_guard_status:"active",service_remote_desktop_status:"active",
    presence:{is_online:true,status:{is_online:true,boot_id:"boot",agent_version:"1.4.14",
      reported_at:"2026-12-12T12:00:00Z"},system:{is_online:true}},
    ubuntu_update_inventory:{state:"known",update_count:0,error:null},
    firmware:{supported:true,stale:false,error:null,update_count:0,update_available:false}};
}
test("current exact administrative data and increasing boot-bound report time",()=>{
  const first=controlProjection(client(),3);
  assert.equal(first.ubuntuCount,0);
  assert.equal(first.firmwareCount,0);
  assert.equal(first.refreshInterval,"900");
  const next=client();next.presence.status.reported_at="2026-12-12T12:00:30Z";
  assert.equal(newerControl(first,controlProjection(next,3)),false,"Presence heartbeat alone is not telemetry");
  next.diagnostics_updated_at="2026-12-12T12:00:29Z";
  assert.equal(newerControl(first,controlProjection(next,3)),false,"Client clock observation must advance too");
  next.client_time_utc="2026-12-12T12:00:29Z";
  assert.equal(newerControl(first,controlProjection(next,3)),true);
  assert.equal(newerControl(first,first),false);
  next.presence.status.boot_id="other";
  assert.equal(newerControl(first,controlProjection(next,3)),false);
  for(const patch of [{client_id:4},{network_has_connection:false},{ntp_enabled:false},
    {active_network_ip:""},{active_network_interface:null},{active_network_type:" "},
    {diagnostics_updated_at:null},{client_time_utc:"invalid"},
    {firmware:{...client().firmware,stale:true}},{ubuntu_update_inventory:{...client().ubuntu_update_inventory,state:"stale"}}])
    assert.throws(()=>controlProjection({...client(),...patch},3));
});
test("diagnostics requires current actual media and correct client",()=>{
  const value={client_id:3,generation_current:true,agent_fresh:true,media_recent:true,
    generation_state:"running",producer_state:"running"};
  assert.equal(diagnosticsProjection(value,3),"Medieaktivitet verificeret");
  for(const patch of [{client_id:4},{generation_current:false},{media_recent:false},{agent_fresh:false}])
    assert.throws(()=>diagnosticsProjection({...value,...patch},3));
});
test("closed administration projection matches exact target and current client; no order authority",()=>{
  const value={managed_catalog:true,phase:"standard_baseline",client_inventory_complete:true,
    active_deployments_complete:true,pending_rollbacks_complete:true,authorization_active:false,
    fleet_open:false,cutover_enabled:false,rollback_available:false,fresh_install_open:false,
    revision:2,stable_version:"1.4.13",managed_rollout:{review_available:false,target_version:"1.4.14"},
    available_clients:[{id:3,name:"Synthetic",reported_version:"1.4.14"}],active_deployments:[]};
  const first=releaseProjection(value,3);
  assert.equal(first.search,"Synthetic 3");
  assert.equal(sameRelease(first,releaseProjection(value,3)),true);
  assert.equal(sameRelease(first,releaseProjection({...value,revision:3},3)),false);
  for(const patch of [{fleet_open:true},{active_deployments:[{client_id:3}]},
    {available_clients:[{id:3,name:"Synthetic",reported_version:"1.4.13"}]},
    {managed_rollout:{...value.managed_rollout,review_available:true}}])
    assert.throws(()=>releaseProjection({...value,...patch},3));
});
test("all exact administrative observations required without arbitrary fields",()=>{
  const report=Object.fromEntries(ADMIN_OBSERVATIONS.map(key=>[key,true]));
  assert.equal(assertAdministrativeObservations(report),true);
  assert.throws(()=>assertAdministrativeObservations({...report,control_automatic_refresh:false}));
  assert.throws(()=>assertAdministrativeObservations({...report,browser_order_receipt_verified:true}));
  delete report.control_network_values;
  assert.throws(()=>assertAdministrativeObservations(report));
});
