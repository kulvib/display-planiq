/** Actual separate production-component build and Chromium execution.
 * All values and transport are synthetic, local and non-authorizing.
 */
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {createServer} from "node:http";
import {mkdtemp,readFile,rm,stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import {isAbsolute,join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {performance} from "node:perf_hooks";
import {buildLocalControlRoom} from "./buildLocalControlRoomQualification.mjs";
import {connectMachineBrowser,waitForMachineBrowserTarget} from "./runMachineBrowserRead.mjs";
import {restrictedControlRows,localMediaDiagnosticRows,formatDiagnosticValue} from "../src/utils/controlRoomReadValues.mjs";
import {LOCAL_CONTROL_PATH,LOCAL_CONTROL_READ,LOCAL_CONTROL_REFRESH_MS} from "../src/qualification/localControlRoomContract.mjs";
import {sample} from "../tests/fixtures/machineBrowserFixture.mjs";

const chrome=process.env.CHROME_PATH;
assert.ok(typeof chrome==="string"&&isAbsolute(chrome)&&(await stat(chrome)).isFile());
async function until(fn,ms=20000){
  const end=performance.now()+ms;
  while(performance.now()<end){const v=await fn();if(v)return v;await delay(100);}
  throw Error("Local browser deadline exceeded");
}
const chromeRunning=child=>Boolean(child?.pid)&&child.exitCode===null&&child.signalCode===null;
async function stopFixtureChrome(child,profile){
  if(chromeRunning(child)){
    child.kill("SIGTERM");
    for(let i=0;i<20&&chromeRunning(child);i++)await delay(100);
    if(chromeRunning(child)){
      child.kill("SIGKILL");
      for(let i=0;i<20&&chromeRunning(child);i++)await delay(100);
    }
    assert.ok(!chromeRunning(child),"Fixture Chrome did not exit");
  }
  await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200});
}
async function startFixtureChrome(){
  // Retry only CI infrastructure startup, before navigation or any fixture
  // request/evidence. Every actual browser assertion still runs exactly once.
  const attempts=process.env.GITHUB_ACTIONS==="true"?2:1;
  for(let attempt=1;attempt<=attempts;attempt++){
    const profile=await mkdtemp(join(tmpdir(),"planiq-local-control-ci-"));
    const args=["--headless=new","--disable-dev-shm-usage","--disable-background-networking","--disable-component-update",
      "--disable-sync","--no-first-run","--no-default-browser-check","--no-proxy-server",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
      "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0","--window-size=1280,1200",
      "--user-data-dir="+profile,"about:blank"];
    if(process.env.GITHUB_ACTIONS==="true")args.unshift("--no-sandbox");
    const env=Object.fromEntries(["PATH","HOME","LANG","LC_ALL","TMPDIR"].filter(k=>process.env[k]).map(k=>[k,process.env[k]]));
    let child,launchError,stderr="";
    try{
      child=spawn(chrome,args,{stdio:["ignore","ignore","pipe"],env});
      child.on("error",error=>{launchError=error;});
      child.stderr.on("data",chunk=>{stderr=(stderr+chunk.toString()).slice(-4096);});
      const port=await until(async()=>{
        if(launchError)throw launchError;
        assert.ok(chromeRunning(child),"Fixture Chrome exited before DevTools readiness");
        try{
          const p=Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0]);
          return Number.isInteger(p)&&p>0&&p<65536?p:false;
        }catch{return false;}
      });
      return {child,profile,port,isRunning:()=>!launchError&&chromeRunning(child)};
    }catch(error){
      const detail=String(error?.message||error);
      console.warn("LOCAL_CONTROL_CHROME_STARTUP_FAILED",JSON.stringify({
        attempt,exitCode:child?.exitCode??null,signal:child?.signalCode??null,detail,stderr
      }));
      await stopFixtureChrome(child,profile);
      if(attempt===attempts)throw Error("Local Control Room Chrome did not become ready",{cause:error});
    }
  }
  throw Error("Unreachable Chrome startup state");
}
function fixture(sequence,stale=false){
  const value=sample(sequence);
  if(sequence===2&&stale)value.projection.control.diagnostics.updated_at=sample().projection.control.diagnostics.updated_at;
  return {schema_version:2,scope:value.scope,sequence,sampled_at:value.sampled_at,control:value.projection.control,
    media:{generation_id:"fixture-generation",generation_state:"running",generation_current:true,agent_fresh:true,
      media_recent:true,producer_state:"running",sequence,last_manifest_at:value.sampled_at,
      last_upload_at:value.sampled_at,agent_reported_at:value.sampled_at},
    private_fields:{active_network_type:"LAN",active_network_ip:sequence===1?"192.0.2.10":"192.0.2.11",
      active_network_interface:"eth0",kiosk_url:sequence===1?"https://example.invalid/first":"https://example.invalid/second"},
    browser_qualification:false,physical_qualification:false,promotion_authorized:false,deployment_authorized:false};
}
async function scenario(dist,stale){
  const reads=[],requests=[];
  const server=createServer(async(req,res)=>{
    try{
      if(req.method!=="GET"||req.headers.authorization||req.headers.cookie){res.writeHead(403).end();return;}
      const path=req.url;requests.push(path);
      let body,type;
      if(path===LOCAL_CONTROL_READ){
        reads.push(performance.now());
        if(reads.length>2){res.writeHead(409).end();return;}
        body=Buffer.from(JSON.stringify(fixture(reads.length,stale)));type="application/json";
      }else if(path===LOCAL_CONTROL_PATH||/^\/assets\/[A-Za-z0-9_-]+\.(?:js|css)$/.test(path)){
        body=await readFile(join(dist,path.slice(1)));
        type=path.endsWith(".html")?"text/html; charset=utf-8":path.endsWith(".css")?"text/css":"application/javascript";
      }else{res.writeHead(404).end();return;}
      res.writeHead(200,{"Content-Type":type,"Content-Length":body.length,"Cache-Control":"no-store",
        "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'",
        "X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"}).end(body);
    }catch{res.writeHead(500).end();}
  });
  let browser,peer;
  try{
    await new Promise((ok,fail)=>{server.once("error",fail);server.listen(0,"127.0.0.1",ok);});
    browser=await startFixtureChrome();
    const {port,isRunning}=browser;
    const target=await waitForMachineBrowserTarget(port,isRunning);
    peer=await connectMachineBrowser(target.webSocketDebuggerUrl,port);
    await peer.send("Page.enable");
    await peer.send("Network.enable");
    await peer.send("Network.setCacheDisabled",{cacheDisabled:true});
    const url="http://localhost:"+server.address().port+LOCAL_CONTROL_PATH;
    const nav=await peer.send("Page.navigate",{url});
    assert.ok(!nav.errorText);
    const surface='[data-testid="local-control-surface"]';
    const tree=await peer.send("Page.getFrameTree");
    const world=await peer.send("Page.createIsolatedWorld",{frameId:tree.frameTree.frame.id,
      worldName:"clientflow-local-control-ci-observer"});
    assert.ok(Number.isInteger(world.executionContextId)&&world.executionContextId>0);
    const observer=await readFile(join(dist,"assets/local-control-observer.js"),"utf8");
    async function observedByWorker(value){
      const result=await peer.send("Runtime.evaluate",{contextId:world.executionContextId,
        expression:`(()=>{${observer}\nreturn ClientFlowLocalObservation.observe(${JSON.stringify(value)},${JSON.stringify(url)});})()`,
        returnByValue:true,silent:true});
      assert.ok(!result.exceptionDetails);
      return result.result.value;
    }
    async function rendered(sequence){
      await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(surface)})?.dataset.phase==="observed"&&
        Number(document.querySelector(${JSON.stringify(surface)})?.dataset.sequence)===${sequence}`));
      const value=fixture(sequence);
      const rows=[...restrictedControlRows(value.control),...localMediaDiagnosticRows(value.media)];
      const expected=Object.fromEntries(rows.map(row=>[row.proofKey,formatDiagnosticValue(row.value,row.fallback||"ukendt")]));
      const observed=await peer.evaluate(`(()=>{const result={values:{},private:{},kiosk:null,refresh:null};
        if(location.href!==${JSON.stringify(url)}||document.visibilityState!=="visible")return null;
        for(const key of ${JSON.stringify(Object.keys(expected))}){
          const e=document.querySelector('[data-testid="machine-'+key+'"]');
          if(!e||!e.getClientRects().length)return null;result.values[key]=e.innerText.trim();}
        for(const key of ["active_network_type","active_network_ip","active_network_interface"]){
          const e=document.querySelector('[data-testid="local-control-'+key+'"]');
          if(!e||!e.getClientRects().length)return null;result.private[key]=e.innerText.trim();}
        const field=key=>{const e=document.querySelector('[data-testid="'+key+'"]');
          return e?.tagName==="INPUT"&&e.disabled&&e.getClientRects().length?e.value:null;};
        result.kiosk=field("local-control-kiosk_url");result.refresh=field("machine-refresh_interval");
        return result;})()`);
      assert.deepEqual(observed,{values:expected,private:Object.fromEntries(Object.entries(value.private_fields).filter(([k])=>k!=="kiosk_url")),
        kiosk:value.private_fields.kiosk_url,refresh:String(value.control.browser_refresh_interval_sec)});
      assert.equal(await observedByWorker(value),true);
      assert.equal(await observedByWorker({...value,private_fields:{...value.private_fields,
        active_network_ip:"192.0.2.99"}}),false);
    }
    await rendered(1);
    assert.equal(reads.length,1);
    if(stale){
      await until(()=>peer.evaluate(`document.querySelector(${JSON.stringify(surface)})?.dataset.phase==="denied"&&
        !document.querySelector('[data-testid="local-control-kiosk_url"]')`),LOCAL_CONTROL_REFRESH_MS+15000);
    }else{
      await until(()=>peer.evaluate(`Number(document.querySelector(${JSON.stringify(surface)})?.dataset.sequence)===2`),
        LOCAL_CONTROL_REFRESH_MS+15000);
      await rendered(2);
    }
    assert.equal(reads.length,2);
    assert.ok(reads[1]-reads[0]>=LOCAL_CONTROL_REFRESH_MS-20);
    assert.ok(requests.every(path=>path===LOCAL_CONTROL_PATH||path===LOCAL_CONTROL_READ||path==="/favicon.ico"||
      /^\/assets\/[A-Za-z0-9_-]+\.(?:js|css)$/.test(path)));
  }finally{
    peer?.close();
    try{
      if(browser)await stopFixtureChrome(browser.child,browser.profile);
    }finally{
      await new Promise(ok=>{server.close(ok);server.closeAllConnections();});
    }
  }
}
const directory=await mkdtemp(join(tmpdir(),"planiq-local-control-build-"));
try{
  const dist=join(directory,"dist");
  await buildLocalControlRoom(dist);
  await scenario(dist,false);
  await scenario(dist,true);
  console.log("LOCAL_CONTROL_ROOM_CHROMIUM_FIXTURE=PASS (synthetic only; physical qualification=false)");
}finally{await rm(directory,{recursive:true,force:true,maxRetries:5,retryDelay:200});}
