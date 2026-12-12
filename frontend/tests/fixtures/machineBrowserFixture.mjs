export const scope={runtime_commit:"a".repeat(40),source_commit:"b".repeat(40),release_id:"clientflow-1.4.15-seq-1265",
  client_id:3,epoch:"c".repeat(64)};
function history(scope,clientName,historyAt) {
  const stamp = minute => new Date(Date.parse(historyAt)+minute*60000).toISOString();
  const updates = [0,10,20].map((minute,i)=>({id:"00000000-0000-4000-8000-00000000000"+i,
    client_id:scope.client_id,client_name:clientName,target_release_id:scope.release_id,target_version:"1.4.15",
    state:"succeeded",observed_release_id:scope.release_id,requested_at:stamp(minute),
    completed_at:stamp(minute+1),state_updated_at:stamp(minute+1)}));
  const rollbacks = ["server","local"].map((kind,i)=>({operation_id:"11111111-1111-4111-8111-11111111111"+i,
    client_id:scope.client_id,client_name:clientName,source_release_id:scope.release_id,
    target_release_id:"clientflow-1.4."+(14-i)+"-seq-"+(1264-i),installation_source:kind,state:"succeeded",
    observed_release_id:"clientflow-1.4."+(14-i)+"-seq-"+(1264-i),completed_at:stamp(5+10*i)}));
  return {updates,rollbacks};
}
export function sample(sequence=1,{scope:readScope=scope,clientName="test",
  sampledAt=sequence===1?"2026-12-12T12:00:01Z":"2026-12-12T12:00:22Z",
  statusAt=sequence===1?"2026-12-12T12:00:00Z":"2026-12-12T12:00:15Z",
  historyAt="2026-12-12T11:00:00Z"}={}) {
  return {schema_version:4,scope:{...readScope},sequence,sampled_at:sampledAt,
    browser_qualification:false,deployment_authorized:false,promotion_authorized:false,
    projection:{control:{client_id:readScope.client_id,client_version:"1.4.15",ubuntu_version:"26.04",network_status:"ok",
      network_has_connection:true,browser_fullscreen:"fullscreen",system_timezone:"Europe/Copenhagen",
      ntp_enabled:true,ntp_synchronized:true,browser_refresh_interval_sec:60,
      presence:{is_online:true,system:{is_online:true},status:{reported_at:statusAt,
        status_reported_at:statusAt}},
      diagnostics:{uptime:"120",updated_at:statusAt,client_time_utc:statusAt,
        services:{service_clientflow_status:"active",service_browser_guard_status:"active",
          service_remote_terminal_status:"active",service_remote_desktop_status:"active"}},
      ubuntu_update_inventory:{state:"known",error:null,update_count:0},
      firmware:{supported:true,error:null,stale:false,update_count:0,update_available:false}},
    release:{stable_version:"1.4.14",revision:9,client:{id:readScope.client_id,name:clientName,reported_version:"1.4.15",
      version_reported_at:statusAt},history_sha256:"f".repeat(64),history:history(readScope,clientName,historyAt),
      surface_sha256:"e".repeat(64),fleet_count:2,active_updates_count:0,active_rollbacks_count:0,pending_recoveries_count:0}}};
}
