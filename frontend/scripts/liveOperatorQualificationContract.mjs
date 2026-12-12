// Live browser observations are not release authority. Keep this contract
// independent of Chrome and of user credentials so CI can exercise it.
import assert from "node:assert/strict";

export function parseLiveArguments(args) {
  const keys = new Set(["--origin", "--api-origin", "--client", "--commit", "--chrome"]);
  const values = {};
  assert.equal(args.length, keys.size * 2, "All five arguments are required");
  for (let i=0;i<args.length;i+=2) {
    assert.ok(keys.delete(args[i]), "Unknown or duplicate argument");
    values[args[i].slice(2)] = args[i+1];
  }
  function origin(value) {
    const url = new URL(value);
    assert.ok(url.protocol==="https:" && !url.username && !url.password &&
      url.pathname==="/" && !url.search && !url.hash, "Exact HTTPS origin required");
    return url.origin;
  }
  assert.match(values.client,/^[1-9][0-9]{0,9}$/);
  assert.match(values.commit,/^[a-f0-9]{40}$/);
  assert.ok(values.chrome.startsWith("/") && !values.chrome.includes("\\0"),
    "Absolute Chrome executable required");
  return {origin:origin(values.origin),apiOrigin:origin(values["api-origin"]),
    clientId:Number(values.client),commit:values.commit,chrome:values.chrome};
}

export function exactApiRead(response, apiOrigin, clientId) {
  try {
    const u=new URL(response.url);
    if(u.origin!==apiOrigin || response.status!==200 ||
       response.fromDiskCache || response.fromServiceWorker) return null;
    const paths=new Map([
      ["/api/auth/me","auth"],
      ["/api/clients/"+clientId+"/chrome-status","control_room"],
      ["/api/clients/"+clientId+"/livestream-diagnostics","diagnostics"],
      ["/api/clientflow/release-administration","release_administration"],
    ]);
    return paths.get(u.pathname) || null;
  } catch { return null; }
}

export function advancingVideo(first,last) {
  return Boolean(first && last && first.ready && last.ready &&
    Number.isFinite(first.time) && Number.isFinite(last.time) &&
    last.time>first.time+0.15 && first.width===last.width && first.height===last.height &&
    Number.isSafeInteger(last.width) && Number.isSafeInteger(last.height) &&
    last.width>=16 && last.height>=16 && last.width*last.height<=32*1024*1024);
}

export function sameRdp(first,last) {
  return Boolean(first && last && first.connected===true && last.connected===true &&
    Number.isFinite(first.documentEpoch) && first.documentEpoch===last.documentEpoch &&
    first.width===last.width && first.height===last.height &&
    Number.isSafeInteger(last.width) && Number.isSafeInteger(last.height) &&
    last.width>=16 && last.height>=16);
}

export function liveReport({clientId,commit,observations}) {
  const required=["release_administration","rd_connection","livestream_initial_playback",
    "short_real_tab_switch","hidden_timeout_and_resume","absolute_timeout_and_restart",
    "rd_connection_preserved","control_room_system","control_room_network",
    "control_room_configuration","control_room_diagnostics"];
  assert.ok(Number.isSafeInteger(clientId)&&clientId>0);
  assert.match(commit,/^[a-f0-9]{40}$/);
  assert.deepEqual(Object.keys(observations).sort(),required.slice().sort());
  assert.ok(required.every(key=>observations[key]===true));
  return {schema_version:1,scope:"live_authenticated_operator_browser_observation",
    client_id:clientId,frontend_commit:commit,observations,
    server_installation_binding_verified:false,physical_qualification:false,
    human_attestation_created:false,promotion_authorized:false,deployment_authorized:false};
}
