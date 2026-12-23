import test from "node:test";
import assert from "node:assert/strict";
import {createPublicKey, verify, generateKeyPairSync, createHash} from "node:crypto";
import {AUDIENCE, BASE, canonical, establish, establishWithRetry, githubToken, boundedJson, validateChallenge, finalizeRead} from "../scripts/machineBrowserIdentity.mjs";

const expected = {commit:"a".repeat(40), source:"b".repeat(40),
  release:"clientflow-1.4.15-seq-1265", runId:"123"};
const scope = {runtime_commit:expected.commit, source_commit:expected.source,
  release_id:expected.release, client_id:3, epoch:"c".repeat(64)};
const response = {schema_version:1, scope, lease:{id:"e".repeat(64),expires_at:Math.floor(Date.now()/1000)+120,max_reads:2}, key_possession_verified:true,
  human_session_created:false, browser_qualification:false, deployment_authorized:false,
  promotion_authorized:false};

test("fresh in-memory key signs the actual server challenge, not a local assertion", async () => {
  let challenge;
  const calls = [];
  const result = await establish({expected, token:"short-token", request:async (url, opts, settings) => {
    calls.push(url);
    assert.equal(opts.headers.Authorization, "Bearer short-token");
    assert.equal(settings.pending, true);
    const body = JSON.parse(opts.body);
    if (url === BASE + "/challenge") {
      assert.deepEqual(Object.keys(body), ["public_key"]);
      challenge = {schema_version:1, nonce:"d".repeat(64), public_key:body.public_key,
        run_id:expected.runId, expires_at:Math.floor(Date.now()/1000)+40, scope};
      return challenge;
    }
    assert.equal(url, BASE + "/verify");
    assert.equal(body.nonce, challenge.nonce);
    const key = createPublicKey({format:"jwk", key:{kty:"OKP", crv:"Ed25519",
      x:Buffer.from(challenge.public_key,"hex").toString("base64url")}});
    assert.ok(verify(null, Buffer.from("clientflow/machine-browser-key/v1\0" + canonical(challenge),"ascii"),
      key, Buffer.from(body.signature,"hex")));
    return response;
  }});
  assert.equal(result.privateKey.type, "private");
  assert.deepEqual(result.scope, scope);
  assert.deepEqual(result.lease, response.lease);
  assert.deepEqual(calls, [BASE + "/challenge", BASE + "/verify"]);
});

test("reject changed key, scope, run, expiry or authority; pending is not success", async () => {
  const key = "e".repeat(64);
  const value = {schema_version:1, nonce:"d".repeat(64), public_key:key,
    run_id:"123", expires_at:140, scope};
  for (const change of [{public_key:"f".repeat(64)}, {scope:{...scope,release_id:"clientflow-1.4.14-seq-1264"}},
    {run_id:"124"}, {expires_at:99}, {expires_at:200}, {scope:{...scope,extra:true}}]) {
    assert.throws(() => validateChallenge({...value,...change},key,expected,100));
  }
  assert.equal(await establish({expected, token:"short-token", request:async()=>null}), null);
  await assert.rejects(establish({expected, token:"short-token", request:async (url,opts)=>{
    if (url.endsWith("/challenge")) return {...value,public_key:JSON.parse(opts.body).public_key,
      expires_at:Math.floor(Date.now()/1000)+40};
    return {...response,promotion_authorized:true};
  }}));
});

test("OIDC audience is separate and credentials cannot follow a redirect", async () => {
  const env = {ACTIONS_ID_TOKEN_REQUEST_URL:"https://issuer.example/token?api-version=2.0",
    ACTIONS_ID_TOKEN_REQUEST_TOKEN:"runner-token"};
  const token = await githubToken(env, async (url,opts)=>{
    assert.equal(url.searchParams.get("audience"), AUDIENCE);
    assert.equal(opts.headers.Authorization, "Bearer runner-token");
    return {value:"oidc-token"};
  });
  assert.equal(token, "oidc-token");
  await assert.rejects(githubToken({...env,ACTIONS_ID_TOKEN_REQUEST_URL:"https://issuer.example/token?audience=other"}));
  await assert.rejects(boundedJson(BASE,{}, {transport:async (_url,opts)=>{
    assert.equal(opts.redirect,"error");
    return new Response(null,{status:302,headers:{location:"https://other.example"}});
  }}));
  assert.equal(await boundedJson(BASE,{}, {pending:true,transport:async()=>new Response(null,{status:409})}), null);
  await assert.rejects(boundedJson(BASE,{}, {transport:async()=>new Response(JSON.stringify({data:"x".repeat(17000)}),
    {status:200,headers:{"content-type":"application/json"}})}));
});


test("final receipt signs the actual two response digests and never requests authority", async () => {
  const {publicKey,privateKey}=generateKeyPairSync("ed25519");
  const verified={scope,lease:response.lease,privateKey};
  const observation={response_sha256:["a".repeat(64),"b".repeat(64)],rendered_read_pair:true,fleet_search_round_trip:true,
    automatic_refresh_verified:true,machine_history_rendered:true,machine_history_sha256:"f".repeat(64),
    release_surface_rendered:true,release_surface_sha256:"e".repeat(64)};
  const result={schema_version:4,isolated_browser_read_receipt_verified:true,isolated_automatic_refresh_verified:true,
    machine_order_history_rendered_verified:true,machine_release_surface_rendered_verified:true,browser_qualification:false,
    physical_qualification:false,deployment_authorized:false,promotion_authorized:false};
  const args={verified,observation,token:"short-token",runId:"123"};
  assert.equal(await finalizeRead({...args,request:async (url,opts)=>{
    assert.equal(url,BASE+"/read-receipt");
    assert.equal(opts.headers.Authorization,"Bearer short-token");
    const {report,signature}=JSON.parse(opts.body);
    assert.deepEqual(report.scope,scope);
    assert.deepEqual(report.response_sha256,observation.response_sha256);
    assert.equal(report.automatic_refresh_verified,true);
    assert.equal(report.machine_history_rendered,true);
    assert.equal(report.machine_history_sha256,observation.machine_history_sha256);
    assert.equal(report.release_surface_rendered,true);
    assert.equal(report.release_surface_sha256,observation.release_surface_sha256);
    assert.equal(report.lease_sha256,createHash("sha256").update(verified.lease.id,"ascii").digest("hex"));
    assert.ok(verify(null,Buffer.from("clientflow/machine-browser-read-receipt/v4\0"+canonical(report),"ascii"),
      publicKey,Buffer.from(signature,"hex")));
    return result;
  }}),true);
  assert.equal(await finalizeRead({...args,request:async()=>null}),false);
  await assert.rejects(finalizeRead({...args,request:async()=>({...result,physical_qualification:true})}));
  await assert.rejects(finalizeRead({...args,observation:{...observation,automatic_refresh_verified:false}}));
  await assert.rejects(finalizeRead({...args,observation:{...observation,machine_history_rendered:false}}));
  await assert.rejects(finalizeRead({...args,observation:{...observation,release_surface_rendered:false}}));
  await assert.rejects(finalizeRead({...args,request:async()=>({...result,machine_release_surface_rendered_verified:false})}));
  await assert.rejects(finalizeRead({...args,observation:{...observation,response_sha256:["a".repeat(64)]}}));
});


test("retry only declined initial challenge and keep bounded attempts", async () => {
  const calls=[], waits=[];
  const request=async (url, opts)=>{
    calls.push(url);
    if(url.endsWith("/challenge") && calls.length===1) return null;
    if(url.endsWith("/challenge")) return {schema_version:1,nonce:"d".repeat(64),
      public_key:JSON.parse(opts.body).public_key,run_id:expected.runId,
      expires_at:Math.floor(Date.now()/1000)+40,scope};
    return response;
  };
  assert.ok(await establishWithRetry({expected,token:"short-token",request},
    {wait:async ms=>waits.push(ms)}));
  assert.deepEqual(calls,[BASE+"/challenge",BASE+"/challenge",BASE+"/verify"]);
  assert.deepEqual(waits,[8000]);
  let attempts=0;
  assert.equal(await establishWithRetry({expected,token:"short-token",request:async()=>{attempts++;return null;}},
    {wait:async()=>{}}),null);
  assert.equal(attempts,3);
  calls.length=0;
  waits.length=0;
  const uncertain=async (url,opts)=>{
    calls.push(url);
    if (url.endsWith("/verify")) return null;
    return {schema_version:1,nonce:"d".repeat(64),public_key:JSON.parse(opts.body).public_key,
      run_id:expected.runId,expires_at:Math.floor(Date.now()/1000)+40,scope};
  };
  assert.equal(await establishWithRetry({expected,token:"short-token",request:uncertain},
    {wait:async ms=>waits.push(ms)}),null);
  assert.deepEqual(calls,[BASE+"/challenge",BASE+"/verify"]);
  assert.deepEqual(waits,[]);
});
