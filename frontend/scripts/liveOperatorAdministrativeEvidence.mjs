/** Content-free comparisons of real operator DOM with completed live reads.
 * Values are confined to the disposable browser/run process, never returned
 * in the signed report, logs, screenshots or server receipt.
 */
import assert from "node:assert/strict";
import {ubuntuInventoryView,firmwareInventoryView,livestreamDiagnosticsView} from "../src/utils/controlRoomPresentation.mjs";
import {formatDiagnosticDate} from "../src/utils/controlRoomReadValues.mjs";

export const ADMIN_OBSERVATIONS=Object.freeze([
  "release_rendered_catalog_and_client","release_read_only_refresh",
  "control_system_and_update_values","control_network_values",
  "control_configuration_values","control_diagnostics_values",
  "control_automatic_refresh",
]);

const nonempty=value=>typeof value==="string"&&value.trim().length>0&&value.length<=2048;
function stamp(value){
  assert.ok(nonempty(value));
  const result=Date.parse(/(?:Z|[+-]\d\d:?\d\d)$/i.test(value)?value:value+"Z");
  assert.ok(Number.isFinite(result));
  return result;
}

export function controlProjection(value,clientId){
  assert.ok(value&&value.client_id===clientId&&value.presence?.is_online===true);
  const domain=value.presence.status;
  assert.ok(domain?.is_online===true&&nonempty(domain.boot_id)&&domain.agent_version===value.client_version);
  assert.match(value.client_version,/^\d+\.\d+\.\d+$/);
  assert.ok(nonempty(value.ubuntu_version)&&nonempty(value.system_timezone)&&
    value.ntp_enabled===true&&value.ntp_synchronized===true&&value.browser_fullscreen==="fullscreen");
  assert.ok(value.network_status==="ok"&&value.network_has_connection===true&&
    [value.active_network_type,value.active_network_ip,value.active_network_interface].every(nonempty));
  assert.ok(typeof value.kiosk_url==="string"&&value.kiosk_url.length<=2048&&
    Number.isSafeInteger(value.browser_refresh_interval_sec)&&value.browser_refresh_interval_sec>=0);
  const ubuntu=ubuntuInventoryView(value),firmware=firmwareInventoryView(value);
  assert.ok(Number.isSafeInteger(ubuntu.count)&&ubuntu.count>=0&&
    Number.isSafeInteger(firmware.count)&&firmware.count>=0);
  for(const name of ["service_clientflow_status","service_browser_guard_status","service_remote_desktop_status"])
    assert.equal(value[name],"active");
  return {boot:domain.boot_id,reportedAt:domain.reported_at,reportedMs:stamp(domain.reported_at),
    diagnosticsMs:stamp(value.diagnostics_updated_at),clientTimeMs:stamp(value.client_time_utc),
    clientTimeLabel:formatDiagnosticDate(value.client_time_utc),
    version:value.client_version,ubuntuVersion:value.ubuntu_version,
    ubuntuCount:ubuntu.count,firmwareCount:firmware.count,ubuntuLabel:ubuntu.label,
    networkType:value.active_network_type.trim(),networkIp:value.active_network_ip.trim(),
    networkInterface:value.active_network_interface.trim(),kioskUrl:value.kiosk_url,
    refreshInterval:String(value.browser_refresh_interval_sec),timezone:value.system_timezone};
}
export function newerControl(first,last){
  // Presence may advance through a lightweight heartbeat alone. Require
  // fresh measured Status telemetry as well, not merely a new HTTP response.
  return first.boot===last.boot&&first.version===last.version&&last.reportedMs>first.reportedMs&&
    last.diagnosticsMs>first.diagnosticsMs&&last.clientTimeMs>first.clientTimeMs;
}
export function diagnosticsProjection(value,clientId){
  assert.ok(value&&value.client_id===clientId&&value.generation_current===true&&
    value.agent_fresh===true&&value.media_recent===true&&value.generation_state==="running"&&
    value.producer_state==="running");
  return livestreamDiagnosticsView(value).state;
}
export function releaseProjection(value,clientId){
  assert.ok(value&&value.managed_catalog===true&&value.phase==="standard_baseline"&&
    value.client_inventory_complete===true&&value.active_deployments_complete===true&&
    value.pending_rollbacks_complete===true&&value.managed_rollout?.review_available===false&&
    value.authorization_active===false&&value.fleet_open===false&&value.cutover_enabled===false&&
    value.rollback_available===false&&value.fresh_install_open===false&&
    Number.isSafeInteger(value.revision)&&value.revision>0&&
    Array.isArray(value.available_clients)&&value.available_clients.length<=1000&&
    Array.isArray(value.active_deployments));
  assert.match(value.stable_version,/^\d+\.\d+\.\d+$/);
  assert.match(value.managed_rollout.target_version,/^\d+\.\d+\.\d+$/);
  const selected=value.available_clients.filter(row=>row.id===clientId);
  assert.equal(selected.length,1);
  const row=selected[0];
  assert.ok(nonempty(row.name)&&row.reported_version===value.managed_rollout.target_version&&
    !value.active_deployments.some(item=>item.client_id===clientId));
  return {stable:value.stable_version,count:value.available_clients.length,revision:value.revision,
    name:row.name,version:row.reported_version,search:row.name+" "+String(clientId)};
}
export function sameRelease(first,last){
  return ["stable","count","revision","name","version","search"].every(key=>first[key]===last[key]);
}
export function assertAdministrativeObservations(value){
  assert.ok(value&&typeof value==="object"&&!Array.isArray(value));
  assert.deepEqual(Object.keys(value).sort(),[...ADMIN_OBSERVATIONS].sort());
  assert.ok(Object.values(value).every(item=>item===true));
  return true;
}
