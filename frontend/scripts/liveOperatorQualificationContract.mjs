// Live browser observations are not release authority. Keep this contract
// independent of Chrome and of user credentials so CI can exercise it.
import assert from "node:assert/strict";

export function parseLiveArguments(args) {
  const keys = new Set(["--origin", "--api-origin", "--client", "--commit", "--backend-commit", "--chrome"]);
  const values = {};
  assert.equal(args.length, keys.size * 2, "All six arguments are required");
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
  assert.match(values["backend-commit"],/^[a-f0-9]{40}$/);
  assert.ok(values.chrome.startsWith("/") && !values.chrome.includes("\\0"),
    "Absolute Chrome executable required");
  return {origin:origin(values.origin),apiOrigin:origin(values["api-origin"]),
    clientId:Number(values.client),commit:values.commit,backendCommit:values["backend-commit"],chrome:values.chrome};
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

const SHA=/^[a-f0-9]{64}$/;
export function validateCheckpoint(value,{clientId,backendCommit}) {
  assert.ok(value && value.schema_version===1 && value.client_id===clientId &&
    value.runtime_commit===backendCommit && SHA.test(value.epoch) && SHA.test(value.session));
  assert.ok(typeof value.sampled_at==="string" && Number.isFinite(Date.parse(value.sampled_at)));
  assert.ok(value.rd===null || SHA.test(value.rd));
  assert.ok(value.media===null || (value.rd!==null && SHA.test(value.media.generation) &&
    Number.isSafeInteger(value.media.sequence) && value.media.sequence>=0));
  assert.ok(value.control_room_projection_verified===true &&
    value.release_administration_projection_verified===true &&
    value.physical_qualification===false && value.promotion_authorized===false &&
    value.deployment_authorized===false);
  return value;
}
export function sameCheckpoint(first,last) {
  return first.epoch===last.epoch && first.session===last.session &&
    first.runtime_commit===last.runtime_commit && first.client_id===last.client_id &&
    Date.parse(first.sampled_at)<Date.parse(last.sampled_at);
}
export function verifyServerCorrelation(baseline,first,last,final,expected) {
  for(const item of [baseline,first,last,final])validateCheckpoint(item,expected);
  assert.ok(sameCheckpoint(baseline,first)&&sameCheckpoint(first,last)&&sameCheckpoint(last,final),
    "Installation or ordinary login context changed");
  assert.ok(baseline.rd===null && first.rd!==null && first.rd===last.rd && first.rd===final.rd,
    "Ordinary native RD relay identity changed");
  assert.ok(first.media && last.media && first.media.generation===last.media.generation &&
    first.media.sequence<last.media.sequence,"No actual HLS publication advance during ordinary RD");
  return true;
}
export function liveReport({clientId,commit,backendCommit,observations,checkpoints}) {
  const required=["release_administration","rd_connection","livestream_initial_playback",
    "short_real_tab_switch","hidden_timeout_and_resume","absolute_timeout_and_restart",
    "rd_connection_preserved","control_room_system","control_room_network",
    "control_room_configuration","control_room_diagnostics"];
  assert.ok(Number.isSafeInteger(clientId)&&clientId>0);
  assert.match(commit,/^[a-f0-9]{40}$/);
  assert.deepEqual(Object.keys(observations).sort(),required.slice().sort());
  assert.ok(required.every(key=>observations[key]===true));
  assert.match(backendCommit,/^[a-f0-9]{40}$/);
  assert.ok(Array.isArray(checkpoints)&&checkpoints.length===4);
  verifyServerCorrelation(...checkpoints,{clientId,backendCommit});
  return {schema_version:2,scope:"live_authenticated_operator_browser_observation",
    client_id:clientId,frontend_commit:commit,backend_commit:backendCommit,observations,
    server_installation_binding_verified:true,server_rd_hls_correlation_verified:true,
    trusted_browser_receipt_verified:false,physical_qualification:false,
    human_attestation_created:false,promotion_authorized:false,deployment_authorized:false};
}
