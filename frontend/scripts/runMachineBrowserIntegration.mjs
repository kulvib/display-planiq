/** Mandatory executable test of the actual production-built machine route.
 * Every page request is intercepted by a synthetic, deny-by-default CDP
 * fixture. Chromium cannot resolve any external host. No OIDC token, user
 * session, live client, receipt persistence, or physical acceptance exists.
 */
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {createHash,generateKeyPairSync,randomBytes,verify} from "node:crypto";
import {mkdtemp,readFile,realpath,rm,stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import {extname,isAbsolute,join,resolve,sep} from "node:path";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";
import {performance} from "node:perf_hooks";
import {connectMachineBrowser,exerciseMachineBrowser,waitForMachineBrowserTarget} from "./runMachineBrowserRead.mjs";
import {canonical} from "./machineBrowserIdentity.mjs";
import {MACHINE_BROWSER_PATH,MACHINE_FRONTEND_ORIGIN,MACHINE_READ_URL,AUTO_REFRESH_MS,
  validateReadProof} from "../src/qualification/machineBrowserReadContract.mjs";
import {scope as fixtureScope,sample} from "../tests/fixtures/machineBrowserFixture.mjs";

const dist=await realpath(fileURLToPath(new URL("../dist/",import.meta.url)));
const metadata=JSON.parse(await readFile(join(dist,"release.json"),"utf8"));
assert.ok(metadata.product==="PlanIQ Display"&&metadata.component==="frontend"&&/^[a-f0-9]{40}$/.test(metadata.commit));
const chrome=process.env.CHROME_PATH;
assert.ok(typeof chrome==="string"&&isAbsolute(chrome)&&(await stat(chrome)).isFile());
const domain=Buffer.from("clientflow/machine-browser-read/v1\0","ascii");
const types={".html":"text/html; charset=utf-8",".js":"application/javascript; charset=utf-8",
  ".mjs":"application/javascript; charset=utf-8",".css":"text/css; charset=utf-8",
  ".json":"application/json; charset=utf-8",".webmanifest":"application/manifest+json",
  ".png":"image/png",".ico":"image/x-icon",".svg":"image/svg+xml",".woff2":"font/woff2",
  ".woff":"font/woff",".wasm":"application/wasm"};
const rootFiles=new Set(["/release.json","/favicon.ico","/favicon-16x16.png","/favicon-32x32.png",
  "/apple-touch-icon.png","/site.webmanifest","/icon-192.png","/icon-512.png",
  "/icon-maskable-192.png","/icon-maskable-512.png"]);
async function until(fn,ms=20000){
  const end=performance.now()+ms;
  while(performance.now()<end){const v=await fn();if(v)return v;await delay(100);}
  throw Error("Isolated browser deadline exceeded");
}
function fixture(mode,verified,publicKey){
  const reads=[],hashes=[],errors=[],pending=new Set();
  const baseTime=Date.now()-3600000;
  let firstStatus=null,firstRequestAt=null,secondRequestAt=null;
  const cors={"Access-Control-Allow-Origin":MACHINE_FRONTEND_ORIGIN,
    "Access-Control-Allow-Methods":"POST, OPTIONS","Access-Control-Allow-Headers":"Content-Type",
    "Access-Control-Max-Age":"0","Vary":"Origin"};
  async function serve(event,send){
    const {requestId,request}=event.params;
    const url=new URL(request.url);
    const headers=Object.fromEntries(Object.entries(request.headers||{}).map(([k,v])=>[k.toLowerCase(),v]));
    const respond=(status,body,type,extra={})=>send("Fetch.fulfillRequest",{
      requestId,responseCode:status,responseHeaders:Object.entries({"Content-Type":type,
        "Cache-Control":"no-store",...extra}).map(([name,value])=>({name,value})),
      body:Buffer.from(body).toString("base64")});
    const json=(status,value,extra={})=>respond(status,JSON.stringify(value),"application/json; charset=utf-8",extra);
    assert.ok(!headers.authorization&&!headers.cookie,"Fixture must never receive user credentials");
    if(request.url===MACHINE_READ_URL){
      assert.equal(headers.origin,MACHINE_FRONTEND_ORIGIN);
      if(request.method==="OPTIONS"){
        assert.equal(headers["access-control-request-method"],"POST");
        return respond(204,"","text/plain",cors);
      }
      assert.equal(request.method,"POST");
      const proof=validateReadProof(JSON.parse(request.postData));
      const sequence=reads.length+1;
      assert.ok(sequence<=2&&proof.sequence===sequence&&proof.lease_id===verified.lease.id);
      const signed={scope:verified.scope,lease:verified.lease,operation:"read_administration",sequence};
      assert.ok(verify(null,Buffer.concat([domain,Buffer.from(canonical(signed),"ascii")]),
        publicKey,Buffer.from(proof.signature,"hex")),"Synthetic server rejected exact proof");
      reads.push(sequence);
      if(sequence===1)firstRequestAt=performance.now();
      else secondRequestAt=performance.now();
      if(mode==="pending"||mode==="rate_limited"||(mode==="pending_second"&&sequence===2))
        return json(mode==="rate_limited"?429:409,{detail:"synthetic pending"},cors);
      const now=Date.now();
      // Exercise the real checkpoint alignment in the success scenario.
      // Other negative scenarios begin with an already-aged first sample,
      // avoiding redundant idle CI time without changing the actual driver.
      if(sequence===1)firstStatus=new Date(now-(mode==="success"?35000:60000)).toISOString();
      const statusAt=sequence===1||(mode==="stale"&&sequence===2)?firstStatus:new Date(now-1000).toISOString();
      const value=sample(sequence,{scope:verified.scope,clientName:"Synthetic selected client",
        sampledAt:new Date(now).toISOString(),statusAt,historyAt:new Date(baseTime).toISOString()});
      // Make the second rendered projection observably different. The
      // driver must compare actual live DOM, not merely the sequence marker.
      if(sequence===2){
        value.projection.control.diagnostics.uptime="3723";
        value.projection.control.ubuntu_update_inventory.update_count=4;
        value.projection.control.firmware.update_count=2;
        value.projection.control.firmware.update_available=true;
        value.projection.control.browser_refresh_interval_sec=900;
      }
      if(mode==="wrong_scope")value.scope.epoch="e".repeat(64);
      const body=JSON.stringify(value);
      hashes.push(createHash("sha256").update(body).digest("hex"));
      return respond(200,body,"application/json; charset=utf-8",cors);
    }
    assert.equal(url.origin,MACHINE_FRONTEND_ORIGIN,"Unexpected external origin");
    assert.equal(request.method,"GET");
    assert.ok(!url.search&&!url.hash,"Unexpected asset URL");
    const path=url.pathname;
    let file;
    if(path===MACHINE_BROWSER_PATH)file=join(dist,"index.html");
    else if(rootFiles.has(path)||/^\/assets\/[A-Za-z0-9_.-]+$/.test(path))file=join(dist,path.slice(1));
    else throw Error("Unlisted synthetic frontend request");
    if(mode==="wrong_commit"&&path==="/release.json")
      return json(200,{...metadata,commit:"0".repeat(40)});
    file=await realpath(file);
    assert.ok(file.startsWith(dist+sep),"Asset outside built frontend");
    const info=await stat(file);
    assert.ok(info.isFile()&&info.size>0&&info.size<=16*1024*1024,"Invalid fixture asset");
    const type=types[extname(file)];
    assert.ok(type,"Unknown built asset type");
    return respond(200,await readFile(file),type);
  }
  function onEvent(event,send){
    if(event.method==="Runtime.exceptionThrown")errors.push("Browser runtime exception");
    if(event.method!=="Fetch.requestPaused")return;
    const work=serve(event,send).catch(async error=>{
      errors.push(String(error.message).slice(0,160));
      try{await send("Fetch.failRequest",{requestId:event.params.requestId,errorReason:"BlockedByClient"});}catch{}
    });
    pending.add(work);
    void work.finally(()=>pending.delete(work));
  }
  return {onEvent,reads,hashes,errors,pending,
    interval:()=>secondRequestAt===null?null:secondRequestAt-firstRequestAt};
}

async function scenario(mode){
  const profile=await mkdtemp(join(tmpdir(),"planiq-machine-browser-ci-"));
  const {privateKey,publicKey}=generateKeyPairSync("ed25519");
  const verified={scope:{...fixtureScope,runtime_commit:metadata.commit,client_id:9003},
    lease:{id:randomBytes(32).toString("hex"),expires_at:Math.floor(Date.now()/1000)+180,max_reads:2},privateKey};
  const server=fixture(mode,verified,publicKey);
  let browser,peer,stage="launch";
  console.log("MACHINE_BROWSER_FIXTURE_BEGIN="+mode);
  try{
    const args=["--headless=new","--disable-dev-shm-usage","--disable-background-networking",
      "--disable-component-update","--disable-sync","--no-first-run","--no-default-browser-check",
      "--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
      "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0","--window-size=1280,900",
      "--user-data-dir="+profile,"about:blank"];
    // Same disposable hosted CI exception as the existing browser fixture.
    if(process.env.GITHUB_ACTIONS==="true")args.unshift("--no-sandbox");
    const env=Object.fromEntries(["PATH","HOME","LANG","LC_ALL","TMPDIR"].filter(k=>process.env[k]).map(k=>[k,process.env[k]]));
    browser=spawn(chrome,args,{stdio:"ignore",env});
    let failed=false;
    browser.on("error",()=>{failed=true;});
    const port=await until(async()=>{
      assert.ok(!failed&&browser.exitCode===null,"Chromium unavailable");
      try{
        const p=Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0]);
        return Number.isInteger(p)&&p>0&&p<65536?p:false;
      }catch{return false;}
    });
    stage="target discovery";
    const target=await waitForMachineBrowserTarget(port,()=>!failed&&browser.exitCode===null);
    stage="debugger connection";
    peer=await connectMachineBrowser(target.webSocketDebuggerUrl,port,server.onEvent);
    await peer.send("Runtime.enable");
    await peer.send("Fetch.enable",{patterns:[{urlPattern:"*",requestStage:"Request"}]});
    stage="browser interaction";
    console.log("MACHINE_BROWSER_FIXTURE_CONNECTED="+mode);
    if(mode==="wrong_scope"||mode==="stale"){
      const expected=mode==="wrong_scope"?"Browser response scope differs":"Browser status timestamp did not advance";
      await assert.rejects(exerciseMachineBrowser(peer,verified),error=>error.code==="ERR_ASSERTION"&&error.message.includes(expected));
    }else{
      const stages=[];
      const result=await exerciseMachineBrowser(peer,verified,stage=>stages.push(stage));
      if(mode==="success"){
        assert.deepEqual(stages,[]);
        assert.ok(result&&result.rendered_read_pair===true&&result.automatic_refresh_verified===true&&
          result.fleet_search_round_trip===true&&result.machine_history_rendered===true&&result.release_surface_rendered===true);
        assert.deepEqual(result.response_sha256,server.hashes);
        assert.equal(result.machine_history_sha256,"f".repeat(64));
        assert.equal(result.release_surface_sha256,"e".repeat(64));
      }else{
        assert.equal(result,false);
        assert.deepEqual(stages,[mode==="wrong_commit"?"frontend_identity":
          mode==="pending_second"?"automatic_refresh_read":"initial_read"]);
      }
    }
    stage="evidence inventory";
    await Promise.all([...server.pending]);
    assert.deepEqual(server.errors,[],"Fixture/CDP runtime error");
    assert.deepEqual(server.reads,mode==="wrong_commit"?[]:["success","stale","pending_second"].includes(mode)?[1,2]:[1]);
    if(["success","stale","pending_second"].includes(mode))
      assert.ok(server.interval()>=AUTO_REFRESH_MS,"Second actual browser request was not automatic-timer bounded");
    if(mode==="success")
      assert.ok(server.interval()>=40000,"Actual browser did not respect the durable status checkpoint horizon");
    // All reads are synthetic; no production credential, report signer,
    // release receipt write or physical acceptance is present.
    console.log("MACHINE_BROWSER_FIXTURE_"+mode.toUpperCase()+"=PASS");
  }catch(error){
    console.error("MACHINE_BROWSER_FIXTURE_FAILURE",mode,stage,"reads="+server.reads.length,JSON.stringify(server.errors));
    throw error;
  }finally{
    peer?.close();
    if(browser&&browser.exitCode===null){
      browser.kill("SIGTERM");
      for(let i=0;i<20&&browser.exitCode===null;i++)await delay(100);
      if(browser.exitCode===null)browser.kill("SIGKILL");
    }
    await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200});
  }
}
for(const mode of ["success","pending","rate_limited","pending_second","wrong_scope","stale","wrong_commit"])await scenario(mode);
console.log("MACHINE_BROWSER_PRODUCTION_BUILD_FIXTURE=PASS (synthetic only; physical qualification=false)");
