// Establish a short-lived signing identity without a PEM file, user token,
// browser cookie, release authority or manually provisioned public key.
// Keep the private key in this process only. The handshake is not a browser test.
import assert from "node:assert/strict";
import {generateKeyPairSync, sign, createHash} from "node:crypto";
import {readFile} from "node:fs/promises";
import {join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {fileURLToPath} from "node:url";
import {runMachineBrowserRead} from "./runMachineBrowserRead.mjs";

export const AUDIENCE = "planiq-display-live-qualification-runner";
export const BASE = "https://api.display.planiq.dk/api/clientflow/internal/live-qualification-runner";
const DOMAIN = Buffer.from("clientflow/machine-browser-key/v1\0", "ascii");
const DIGEST = /^[a-f0-9]{64}$/;
const COMMIT = /^[a-f0-9]{40}$/;
const RELEASE = /^clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*$/;
const RUN = /^[1-9][0-9]{0,18}$/;
const MAX_JSON = 16384;

export function canonical(value) {
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  if (value !== null && typeof value === "object") {
    return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
  }
  return JSON.stringify(value);
}

function keys(value, expected) {
  assert.ok(value && typeof value === "object" && !Array.isArray(value));
  assert.deepEqual(Object.keys(value).sort(), [...expected].sort());
}

function validateScope(scope, expected) {
  keys(scope, ["runtime_commit", "release_id", "source_commit", "client_id", "epoch"]);
  assert.ok(COMMIT.test(scope.runtime_commit) && scope.runtime_commit === expected.commit &&
    RELEASE.test(scope.release_id) && scope.release_id === expected.release &&
    COMMIT.test(scope.source_commit) && scope.source_commit === expected.source &&
    Number.isSafeInteger(scope.client_id) && scope.client_id > 0 && DIGEST.test(scope.epoch));
}

export function validateChallenge(value, publicKey, expected, now = Math.floor(Date.now()/1000)) {
  keys(value, ["schema_version", "nonce", "public_key", "run_id", "expires_at", "scope"]);
  assert.ok(value.schema_version === 1 && DIGEST.test(value.nonce) &&
    value.public_key === publicKey && RUN.test(value.run_id) && value.run_id === expected.runId &&
    Number.isSafeInteger(value.expires_at) && value.expires_at > now && value.expires_at <= now + 65);
  validateScope(value.scope, expected);
  return value;
}

export function validateVerification(value, challenge) {
  keys(value, ["schema_version", "scope", "lease", "key_possession_verified", "human_session_created",
    "browser_qualification", "deployment_authorized", "promotion_authorized"]);
  assert.ok(value.schema_version === 1 && value.key_possession_verified === true &&
    value.human_session_created === false && value.browser_qualification === false &&
    value.deployment_authorized === false && value.promotion_authorized === false);
  assert.deepEqual(value.scope, challenge.scope);
  keys(value.lease, ["id","expires_at","max_reads"]);
  const now = Math.floor(Date.now()/1000);
  assert.ok(DIGEST.test(value.lease.id) && Number.isSafeInteger(value.lease.expires_at) &&
    value.lease.expires_at > now && value.lease.expires_at <= now + 185 && value.lease.max_reads === 2);
}

export async function boundedJson(url, options, {pending = false, transport = fetch} = {}) {
  const response = await transport(url, {...options, redirect:"error", signal:AbortSignal.timeout(30000)});
  if (pending && [409, 429].includes(response.status)) {
    await response.body?.cancel();
    return null;
  }
  if (response.status !== 200 || !/^application\/json(?:\s*;|$)/i.test(response.headers.get("content-type") || "")) {
    await response.body?.cancel();
    throw Error("Runner HTTP response unavailable");
  }
  const reader = response.body.getReader();
  const chunks = [];
  let length = 0;
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      length += value.byteLength;
      if (length > MAX_JSON) throw Error("Runner response exceeds bound");
      chunks.push(Buffer.from(value));
    }
  } finally {
    await reader.cancel();
  }
  assert.ok(length > 0);
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

export async function githubToken(env, request = boundedJson) {
  const url = new URL(env.ACTIONS_ID_TOKEN_REQUEST_URL);
  assert.ok(url.protocol === "https:" && !url.username && !url.password && !url.hash &&
    !url.searchParams.has("audience") && env.ACTIONS_ID_TOKEN_REQUEST_TOKEN);
  url.searchParams.set("audience", AUDIENCE);
  const response = await request(url, {headers:{Authorization:"Bearer " + env.ACTIONS_ID_TOKEN_REQUEST_TOKEN,
    Accept:"application/json"}});
  assert.ok(typeof response?.value === "string" && response.value.length > 0 && response.value.length <= MAX_JSON);
  return response.value;
}

// Return the scope and in-memory KeyObject only to the caller in this process.
// No private key, OIDC token, proof or nonce may be logged or persisted.
export async function establish({expected, token, request = boundedJson, onPending = () => {}}) {
  assert.ok(COMMIT.test(expected.commit) && COMMIT.test(expected.source) &&
    RELEASE.test(expected.release) && RUN.test(expected.runId) &&
    typeof token === "string" && token.length > 0 && token.length <= MAX_JSON);
  const {publicKey, privateKey} = generateKeyPairSync("ed25519");
  const jwk = publicKey.export({format:"jwk"});
  assert.ok(jwk.kty === "OKP" && jwk.crv === "Ed25519");
  const raw = Buffer.from(jwk.x, "base64url").toString("hex");
  assert.match(raw, DIGEST);
  function post(path, body) {
    return request(BASE + path, {method:"POST", headers:{Authorization:"Bearer " + token,
      Accept:"application/json", "Content-Type":"application/json"}, body:JSON.stringify(body)}, {pending:true});
  }
  const challenge = await post("/challenge", {public_key:raw});
  if (challenge === null) { onPending("challenge"); return null; }
  validateChallenge(challenge, raw, expected);
  const signature = sign(null, Buffer.concat([DOMAIN, Buffer.from(canonical(challenge), "ascii")]), privateKey).toString("hex");
  const verified = await post("/verify", {nonce:challenge.nonce, signature});
  if (verified === null) { onPending("verification"); return null; }
  validateVerification(verified, challenge);
  return {scope:verified.scope, lease:verified.lease, privateKey};
}

export async function finalizeRead({verified, observation, token, runId, request = boundedJson}) {
  assert.ok(observation?.rendered_read_pair === true && observation.fleet_search_round_trip === true &&
    observation.automatic_refresh_verified === true && observation.machine_history_rendered === true &&
    observation.release_surface_rendered === true && typeof observation.release_surface_sha256 === "string" &&
    DIGEST.test(observation.release_surface_sha256) &&
    typeof observation.machine_history_sha256 === "string" && DIGEST.test(observation.machine_history_sha256) &&
    Array.isArray(observation.response_sha256) && observation.response_sha256.length === 2 &&
    observation.response_sha256.every(value => typeof value === "string" && DIGEST.test(value)) &&
    observation.response_sha256[0] !== observation.response_sha256[1] && RUN.test(runId));
  const report = {schema_version:4,scope:verified.scope,run_id:runId,
    lease_sha256:createHash("sha256").update(verified.lease.id,"ascii").digest("hex"),
    response_sha256:observation.response_sha256,rendered_read_pair:true,fleet_search_round_trip:true,
    automatic_refresh_verified:true,machine_history_rendered:true,
    machine_history_sha256:observation.machine_history_sha256,
    release_surface_rendered:true,release_surface_sha256:observation.release_surface_sha256};
  const signature = sign(null,Buffer.from("clientflow/machine-browser-read-receipt/v4\0"+canonical(report),"ascii"),
    verified.privateKey).toString("hex");
  const result = await request(BASE+"/read-receipt",{method:"POST",
    headers:{Authorization:"Bearer "+token,Accept:"application/json","Content-Type":"application/json"},
    body:JSON.stringify({report,signature})},{pending:true});
  if (result === null) return false;
  keys(result,["schema_version","isolated_browser_read_receipt_verified","isolated_automatic_refresh_verified",
    "machine_order_history_rendered_verified","machine_release_surface_rendered_verified","browser_qualification",
    "physical_qualification","deployment_authorized","promotion_authorized"]);
  assert.ok(result.schema_version === 4 && result.isolated_browser_read_receipt_verified === true &&
    result.machine_release_surface_rendered_verified === true &&
    result.isolated_automatic_refresh_verified === true && result.machine_order_history_rendered_verified === true &&
    result.browser_qualification === false && result.physical_qualification === false &&
    result.deployment_authorized === false && result.promotion_authorized === false);
  return true;
}

// Only a declined initial challenge is safe to retry. Never retry an
// uncertain one-use verification or extend a server lease. At most three
// calls over a short bounded interval within the existing scheduled run.
export async function establishWithRetry(options, {wait = delay} = {}) {
  for (let attempt=0; attempt<3; attempt++) {
    let pending;
    const verified=await establish({...options,onPending:stage=>{pending=stage;}});
    if (verified || pending !== "challenge" || attempt===2) return verified;
    await wait(8000);
  }
  return null;
}

async function main(env) {
  assert.ok(env.GITHUB_REPOSITORY === "kulvib/display-planiq" &&
    env.GITHUB_REF === "refs/heads/main" && COMMIT.test(env.GITHUB_SHA) && RUN.test(env.GITHUB_RUN_ID));
  const evidence = JSON.parse(await readFile(join(env.RUNNER_TEMP, "clientflow-live-qualification-evidence.json"), "utf8"));
  assert.ok(evidence.mode === "read_only_oidc_qualification_evidence" &&
    evidence.runtime_commit === env.GITHUB_SHA && evidence.promotion_authorized === false &&
    evidence.deployment_authorized === false);
  const expected = {commit:env.GITHUB_SHA, release:evidence.release_id, source:evidence.source_commit,
    runId:env.GITHUB_RUN_ID};
  const token = await githubToken(env);
  const verified = await establishWithRetry({expected, token});
  if (!verified) {
    console.log("MACHINE_BROWSER_KEY=PENDING");
    return;
  }
  console.log("MACHINE_BROWSER_KEY=VERIFIED_NOT_AUTHORIZED");
  const observation = await runMachineBrowserRead({verified, chrome:env.CHROME_PATH,
    onPending:stage=>{
      assert.ok(["lease_budget","frontend_identity","initial_read","automatic_refresh_read"].includes(stage));
      console.log("MACHINE_BROWSER_READ_PENDING_STAGE="+stage);
    }});
  const stored = observation && await finalizeRead({verified,observation,token,runId:expected.runId});
  if (observation && !stored) console.log("MACHINE_BROWSER_READ_PENDING_STAGE=receipt_finalization");
  console.log(stored ? "MACHINE_BROWSER_READ=SHARED_RELEASE_SURFACE_JOURNAL_VERIFIED_NOT_AUTHORIZED" : "MACHINE_BROWSER_READ=PENDING");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) {
  try {
    await main(process.env);
  } catch {
    // Network exceptions can contain request metadata. Never print them.
    console.error("MACHINE_BROWSER_KEY=UNAVAILABLE");
    process.exitCode = 1;
  }
}
