// Explicit isolated machine surface. It never uses the ordinary auth provider,
// a user cookie, a generic API transport or any mutation endpoint.
import {validateDeploymentHistory, releaseOperationHistory} from "../pages/adminpages/clientflowDeploymentHistory.mjs";

export const MACHINE_BROWSER_PATH = "/_qualification/live-browser";
export const MACHINE_FRONTEND_ORIGIN = "https://display.planiq.dk";
export const MACHINE_READ_URL = "https://api.display.planiq.dk/api/clientflow/internal/live-qualification-runner/read-administration";
export const ARM_EVENT = "planiq-machine-browser-arm-v1";
// Preserve the existing minimum automatic-read separation. The client's
// durable full-status checkpoint is 60 s (status_agent.py), not its 15 s
// presence heartbeat. Allow bounded publication/transport skew; no retry
// or extra read is admitted when the durable timestamp has not advanced.
export const AUTO_REFRESH_MS = 20_000;
export const MAX_AUTO_REFRESH_MS = 70_000;

export function automaticRefreshDelayMs(first) {
  require(first?.sequence === 1);
  const age = Date.parse(first.sampled_at) -
    Date.parse(first.projection.control.presence.status.status_reported_at);
  require(Number.isFinite(age) && age >= 0);
  // Server timestamps, not the qualification browser's wall clock.
  return Math.max(AUTO_REFRESH_MS, MAX_AUTO_REFRESH_MS - age);
}

// Consume a non-success response without retaining or rendering its body.
// A pending status is accepted only after the bounded HTTP body completes.
export async function finishRejectedRead(response) {
  if (response.ok) throw Error("Expected rejected browser read");
  if (response.body) {
    const reader = response.body.getReader();
    let size = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > 16384) {
          await reader.cancel();
          throw Error("Rejected browser read exceeds limit");
        }
      }
    } finally { reader.releaseLock(); }
  }
  return [409,429].includes(response.status) ? "pending" : "denied";
}
const DIGEST = /^[a-f0-9]{64}$/;
const COMMIT = /^[a-f0-9]{40}$/;
const VERSION = /^\d+\.\d+\.\d+$/;
function require(ok) { if (!ok) throw Error("Invalid isolated browser read"); }
function keys(value, expected) {
  require(value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).sort().join(",") === [...expected].sort().join(","));
}
export function validateReadProof(value) {
  keys(value, ["lease_id","sequence","signature"]);
  require(typeof value.lease_id === "string" && DIGEST.test(value.lease_id) &&
    Number.isInteger(value.sequence) && value.sequence >= 1 && value.sequence <= 2 &&
    typeof value.signature === "string" && /^[a-f0-9]{128}$/.test(value.signature));
  return {...value};
}
export function validateReadScope(scope) {
  keys(scope, ["runtime_commit","release_id","source_commit","client_id","epoch"]);
  require(typeof scope.runtime_commit === "string" && COMMIT.test(scope.runtime_commit) &&
    typeof scope.source_commit === "string" && COMMIT.test(scope.source_commit) &&
    typeof scope.release_id === "string" && /^clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*$/.test(scope.release_id) &&
    Number.isSafeInteger(scope.client_id) && scope.client_id > 0 && typeof scope.epoch === "string" && DIGEST.test(scope.epoch));
  return scope;
}

// Same public-data validation for the local-only view; private fields are
// a separate exact schema and are never admitted by the hosted read.
export function validateRestrictedControl(control,scope,sampledAt) {
  keys(control, ["client_id","client_version","ubuntu_version","network_status","network_has_connection",
    "browser_fullscreen","system_timezone","ntp_enabled","ntp_synchronized","browser_refresh_interval_sec",
    "presence","diagnostics","ubuntu_update_inventory","firmware"]);
  require(control.client_id === scope.client_id && typeof control.client_version === "string" &&
    VERSION.test(control.client_version) && typeof control.ubuntu_version === "string" && control.ubuntu_version.length > 0 &&
    control.network_status === "ok" && control.network_has_connection === true && control.browser_fullscreen === "fullscreen" &&
    typeof control.system_timezone === "string" && control.system_timezone.length > 0 &&
    control.ntp_enabled === true && control.ntp_synchronized === true &&
    Number.isSafeInteger(control.browser_refresh_interval_sec) && control.browser_refresh_interval_sec >= 0);
  keys(control.presence, ["is_online","system","status"]);
  keys(control.presence.system, ["is_online"]);
  keys(control.presence.status, ["reported_at","status_reported_at"]);
  require(control.presence.is_online === true && control.presence.system.is_online === true &&
    typeof control.presence.status.reported_at === "string" && Number.isFinite(Date.parse(control.presence.status.reported_at)));
  const statusStamp = control.presence.status.status_reported_at;
  require(typeof statusStamp === "string" && /(?:Z|[+-]\d\d:\d\d)$/.test(statusStamp) &&
    Number.isFinite(Date.parse(statusStamp)) && Date.parse(statusStamp) <= Date.parse(sampledAt));
  const diagnostics = control.diagnostics;
  keys(diagnostics, ["uptime","updated_at","client_time_utc","services"]);
  keys(diagnostics.services, ["service_clientflow_status","service_browser_guard_status",
    "service_remote_terminal_status","service_remote_desktop_status"]);
  require(typeof diagnostics.uptime === "string" && /^\d+$/.test(diagnostics.uptime) &&
    [diagnostics.updated_at,diagnostics.client_time_utc].every(stamp =>
      typeof stamp === "string" && /(?:Z|[+-]\d\d:\d\d)$/.test(stamp) && Number.isFinite(Date.parse(stamp))) &&
    Object.values(diagnostics.services).every(state => state === "active"));
  const ubuntu = control.ubuntu_update_inventory, firmware = control.firmware;
  keys(ubuntu, ["state","error","update_count"]);
  keys(firmware, ["supported","error","stale","update_count","update_available"]);
  require(ubuntu.state === "known" && ubuntu.error === null && Number.isSafeInteger(ubuntu.update_count) && ubuntu.update_count >= 0 &&
    firmware.supported === true && firmware.error === null && firmware.stale === false &&
    Number.isSafeInteger(firmware.update_count) && firmware.update_count >= 0 && firmware.update_available === (firmware.update_count > 0));
  return control;
}

export function validateReadProjection(value, sequence) {
  keys(value, ["schema_version","scope","sequence","sampled_at","projection","browser_qualification",
    "deployment_authorized","promotion_authorized"]);
  require(value.schema_version === 4 && value.sequence === sequence &&
    value.browser_qualification === false && value.deployment_authorized === false && value.promotion_authorized === false &&
    typeof value.sampled_at === "string" && Number.isFinite(Date.parse(value.sampled_at)));
  const scope = value.scope;
  validateReadScope(scope);
  keys(value.projection, ["control","release"]);
  const {control,release} = value.projection;
  validateRestrictedControl(control,scope,value.sampled_at);
  keys(release, ["stable_version","revision","client","history","history_sha256","surface_sha256",
    "fleet_count","active_updates_count","active_rollbacks_count","pending_recoveries_count"]);
  require(typeof release.surface_sha256 === "string" && DIGEST.test(release.surface_sha256) &&
    Number.isSafeInteger(release.fleet_count) && release.fleet_count >= 1 && release.fleet_count <= 1000 &&
    release.active_updates_count === 0 && release.active_rollbacks_count === 0 && release.pending_recoveries_count === 0);
  keys(release.client, ["id","name","reported_version","version_reported_at"]);
  require(typeof release.stable_version === "string" && VERSION.test(release.stable_version) &&
    Number.isSafeInteger(release.revision) && release.revision > 0 &&
    release.client.id === scope.client_id && typeof release.client.name === "string" &&
    release.client.name.length > 0 && release.client.name.length <= 255 &&
    release.client.reported_version === control.client_version && typeof release.client.version_reported_at === "string" &&
    Number.isFinite(Date.parse(release.client.version_reported_at)));
  validateMachineHistory(release,scope,value.sampled_at);
  return value;
}


// Verify exact selected-client history and use the ordinary UI model.
export function validateMachineHistory(release, scope, sampledAt) {
  require(typeof release.history_sha256 === "string" && DIGEST.test(release.history_sha256));
  const history=release.history;
  keys(history, ["updates","rollbacks"]);
  require(Array.isArray(history.updates) && history.updates.length === 3 &&
    Array.isArray(history.rollbacks) && history.rollbacks.length === 2);
  const stamp = value => {
    require(typeof value === "string" && /(?:Z|[+-]\d\d:\d\d)$/.test(value) && Number.isFinite(Date.parse(value)));
    return Date.parse(value);
  };
  const shared = item => item.client_id === scope.client_id && item.client_name === release.client.name &&
    item.state === "succeeded" && stamp(item.completed_at) <= stamp(sampledAt);
  validateDeploymentHistory(history.updates,{limit:3});
  for (const item of history.updates) {
    keys(item, ["id","client_id","client_name","target_release_id","target_version","state",
      "observed_release_id","requested_at","completed_at","state_updated_at"]);
    require(shared(item) && item.target_release_id === scope.release_id &&
      item.observed_release_id === scope.release_id && item.target_version === release.client.reported_version &&
      stamp(item.requested_at) <= stamp(item.completed_at) && stamp(item.state_updated_at) <= stamp(sampledAt));
  }
  for (const [index,item] of history.rollbacks.entries()) {
    keys(item, ["operation_id","client_id","client_name","source_release_id","target_release_id",
      "installation_source","state","observed_release_id","completed_at"]);
    require(shared(item) && item.source_release_id === scope.release_id &&
      item.observed_release_id === item.target_release_id && item.installation_source === ["server","local"][index] &&
      stamp(history.updates[index].completed_at) <= stamp(item.completed_at) &&
      stamp(item.completed_at) <= stamp(history.updates[index+1].requested_at));
  }
  const model=releaseOperationHistory(history.updates,history.rollbacks,true);
  require(model.rollbackVerified && model.rows.length === 5 &&
    new Set(model.rows.map(row=>row.key)).size === 5);
  return model.rows;
}
