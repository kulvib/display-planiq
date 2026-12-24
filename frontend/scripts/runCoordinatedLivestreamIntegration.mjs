/** Actual production lifecycle, Hls.js playback and two real Chromium tabs.
 * CI-only synthetic rolling media + local adapter. Not a real native RDP
 * session, physical proof or production authorization.
 */
import assert from "node:assert/strict";
import {spawn,execFile} from "node:child_process";
import {promisify} from "node:util";
import {createServer} from "node:http";
import {mkdtemp,readFile,rm,stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import {isAbsolute,join,resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {performance} from "node:perf_hooks";
import {connectMachineBrowser,waitForMachineBrowserTarget} from "./runMachineBrowserRead.mjs";

const chrome=process.env.CHROME_PATH,dist=resolve(process.argv[2]||"");
assert.equal(process.env.GITHUB_ACTIONS,"true","Synthetic fixture is hosted CI only");
assert.ok(isAbsolute(chrome)&&(await stat(chrome)).isFile());
const folder=await mkdtemp(join(tmpdir(),"planiq-coordinated-ci-"));
const profile=join(folder,"profile");
const GEN="12345678-1234-4234-8234-123456789abc";
const viewerPattern=/^cf-viewer-v3-([a-f0-9]{32})-([a-f0-9]{32})$/;
const transitions=[],leases=new Map();
let deniedFragment=false,refreshed=false,startingBeats=0;
let midFailureAt=0,midRefresh=false;
let invalid=null,started=0,child,ls,other,server;
const key=(id,source)=>id+" "+source;
async function until(fn,ms=20000){
  const end=performance.now()+ms;
  while(performance.now()<end){
    assert.ok(!invalid,invalid||"Local fixture invalid");
    const result=await fn();if(result)return result;await delay(100);
  }
  throw Error("Coordinated browser observation deadline exceeded");
}
function reply(res,status,type,body){
  const raw=Buffer.isBuffer(body)?body:Buffer.from(body);
  res.writeHead(status,{"Content-Type":type,"Content-Length":raw.length,"Cache-Control":"no-store",
    "Cross-Origin-Opener-Policy":"same-origin","Cross-Origin-Embedder-Policy":"require-corp",
    "Cross-Origin-Resource-Policy":"same-origin","X-Content-Type-Options":"nosniff",
    "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'unsafe-inline' 'self'; "+
      "connect-src 'self'; media-src 'self' blob:; worker-src 'self' blob:; img-src 'self' data:; base-uri 'none'",
    "Referrer-Policy":"no-referrer"}).end(raw);
}
function json(res,value){reply(res,200,"application/json",JSON.stringify(value));}
async function input(req){
  let raw="";
  for await(const part of req){raw+=part.toString("utf8");assert.ok(raw.length<=1024);}
  const value=JSON.parse(raw);
  assert.equal(Object.keys(value).sort().join(","),"operation,source,viewer_id");
  assert.ok(viewerPattern.test(value.viewer_id));
  return value;
}
function currentManifest(){
  const base=Math.min(225,Math.max(0,Math.floor((performance.now()-started)/1000)));
  const lines=["#EXTM3U","#EXT-X-VERSION:3","#EXT-X-TARGETDURATION:1","#EXT-X-MEDIA-SEQUENCE:"+base];
  for(let n=base;n<base+8;n++)lines.push("#EXTINF:1.0,","g-"+GEN+"-segment-"+String(n).padStart(9,"0")+".ts");
  return lines.join("\n")+"\n";
}
function journal(id,source,operation){
  transitions.push({id,source,operation,at:performance.now()});
  assert.ok(transitions.length<=64);
}
const event=(id,source)=>transitions.find(x=>key(x.id,x.source)===key(id,source));
try{
  await promisify(execFile)("ffmpeg",["-hide_banner","-loglevel","error","-f","lavfi","-i",
    "testsrc2=size=256x108:rate=10","-vf","scale=2560:1080:flags=neighbor","-t","240","-an","-c:v","libx264","-preset","ultrafast",
    "-pix_fmt","yuv420p","-g","10","-keyint_min","10","-sc_threshold","0","-bf","0","-f","hls",
    "-hls_time","1","-hls_list_size","0","-hls_segment_filename",join(folder,"segment-%09d.ts"),
    join(folder,"all.m3u8")],{timeout:60000});
  server=createServer(async(req,res)=>{
    try{
      assert.ok(!req.headers.authorization&&!req.headers.cookie);
      if(req.method==="POST"&&req.url==="/coordinated/viewer"){
        const {operation,source,viewer_id:id}=await input(req);
        if(operation==="heartbeat"){
          assert.match(source,/^desktop_(visible|hidden):[0-9]{1,9}$/);
          const existing=leases.get(id);
          if(existing?.ended){reply(res,409,"text/plain","");return;}
          if(!existing){
            assert.ok(source.startsWith("desktop_visible:")&&leases.size<3);
            leases.set(id,{source,ended:false});journal(id,source,operation);
          }else if(existing.source!==source){
            existing.source=source;journal(id,source,operation);
          }
          // Simulate production restart publication lag without advancing
          // the browser clock, changing the deadline or resetting the lease.
          const waiting=leases.size===3&&startingBeats<2;
          if(waiting)startingBeats++;
          json(res,{viewer_id:id,generation_id:GEN,generation_state:waiting?"starting":"running"});return;
        }
        assert.equal(operation,"leave");
        assert.ok(["desktop_hidden_timeout","desktop_absolute_timeout","qualification_closed"].includes(source));
        const lease=leases.get(id);
        if(!lease){reply(res,409,"text/plain","");return;}
        if(!lease.ended){lease.ended=true;journal(id,source,operation);}
        json(res,{viewer_id:id,retired:true});return;
      }
      if(req.method!=="GET"){reply(res,405,"text/plain","");return;}
      if(req.url==="/other.html"){
        reply(res,200,"text/html","<!doctype html><title>Other real tab</title><p>Separate tab</p>");return;
      }
      if(req.url==="/coordinated-livestream.html"||/^\/assets\/[A-Za-z0-9_-]+\.(?:js|css)$/.test(req.url)){
        reply(res,200,req.url.endsWith(".html")?"text/html":req.url.endsWith(".css")?"text/css":"application/javascript",
          await readFile(join(dist,req.url.slice(1))));return;
      }
      const m=/^\/coordinated\/media\/(cf-viewer-v3-[a-f0-9]{32}-[a-f0-9]{32})\/(index\.m3u8|g-12345678-1234-4234-8234-123456789abc-(segment-[0-9]{9}\.ts))$/.exec(req.url);
      if(m){
        const lease=leases.get(m[1]);
        if(!lease||lease.ended){reply(res,409,"text/plain","");return;}
        if(leases.size===2&&m[3]&&!midFailureAt&&performance.now()-started>100000){
          midFailureAt=performance.now();
          await delay(6000);
          reply(res,503,"text/plain","");return;
        }
        if(leases.size===2&&midFailureAt){
          if(m[2]==="index.m3u8")midRefresh=true;
          if(m[3])assert.ok(midRefresh,"resumed fragment replayed before refresh");
        }
        if(leases.size===3){
          assert.equal(startingBeats,2);
          if(m[3]&&!deniedFragment){
            // The installed adapter maps a failed six-second agent exchange
            // to a local 503. Require a new manifest before the next fragment.
            deniedFragment=true;
            await delay(6000);
            reply(res,503,"text/plain","");return;
          }
          if(deniedFragment&&m[2]==="index.m3u8")refreshed=true;
          if(deniedFragment&&m[3])assert.ok(refreshed,"fragment replayed before refresh");
        }
        if(m[2]==="index.m3u8")reply(res,200,"application/vnd.apple.mpegurl",currentManifest());
        else reply(res,200,"video/mp2t",await readFile(join(folder,m[3])));
        return;
      }
      reply(res,404,"text/plain","");
    }catch(error){invalid=String(error.message||error);if(!res.headersSent)reply(res,500,"text/plain","");else res.destroy();}
  });
  await new Promise((ok,fail)=>{server.once("error",fail);server.listen(0,"127.0.0.1",ok);});
  const origin="http://localhost:"+server.address().port;
  const args=["--no-sandbox","--headless=new","--disable-dev-shm-usage","--disable-background-networking",
    "--disable-component-update","--disable-sync","--no-first-run","--no-default-browser-check",
    "--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
    "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0","--window-size=1280,900",
    "--user-data-dir="+profile,"about:blank"];
  child=spawn(chrome,args,{stdio:"ignore",env:Object.fromEntries(["PATH","HOME","LANG","LC_ALL","TMPDIR"]
    .filter(k=>process.env[k]).map(k=>[k,process.env[k]]))});
  child.on("error",()=>{invalid="Chromium startup failed";});
  const port=await until(async()=>{
    assert.equal(child.exitCode,null);
    try{const p=Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0]);
      return Number.isInteger(p)&&p>0&&p<65536?p:false;}catch{return false;}
  });
  const first=await waitForMachineBrowserTarget(port,()=>child.exitCode===null);
  ls=await connectMachineBrowser(first.webSocketDebuggerUrl,port);
  const target=await ls.send("Target.createTarget",{url:origin+"/other.html"});
  const info=await until(async()=>{
    const r=await fetch("http://127.0.0.1:"+port+"/json/list",{signal:AbortSignal.timeout(2000)});
    assert.equal(r.status,200);const list=await r.json();return list.find(x=>x.id===target.targetId);
  });
  other=await connectMachineBrowser(info.webSocketDebuggerUrl,port);
  async function activate(peer,id,hidden){
    await peer.send("Target.activateTarget",{targetId:id});
    await until(async()=>await peer.evaluate("document.visibilityState")==="visible",5000);
    await until(async()=>await hidden.evaluate("document.visibilityState")==="hidden",5000);
  }
  await activate(ls,first.id,other);
  started=performance.now();
  await ls.send("Page.navigate",{url:origin+"/coordinated-livestream.html"});
  const surface='[data-testid="coordinated-livestream"]';
  const state=()=>ls.evaluate(`(()=>{const e=document.querySelector(${JSON.stringify(surface)});
    return e?{phase:e.dataset.phase,id:e.dataset.viewerId,generation:e.dataset.generationId}:null;})()`);
  async function playing(previous=null,timeout=22000){
    const value=await until(async()=>{
      const v=await state();
      return v?.phase==="playing"&&v.id&&v.id!==previous&&v.generation===GEN?v:false;
    },timeout);
    const proof=await ls.evaluate(`new Promise(resolve=>{
      const v=document.getElementById("coordinated-video");let first=null;
      const timer=setTimeout(()=>resolve(false),4000);
      function check(_now,m){
        if(!first){first=m;v.requestVideoFrameCallback(check);return;}
        if(m.mediaTime>first.mediaTime&&m.presentedFrames>first.presentedFrames){
          clearTimeout(timer);resolve(document.visibilityState==="visible"&&!v.paused&&
            v.videoWidth===2560&&v.videoHeight===1080&&getComputedStyle(v).objectFit==="contain");}
        else v.requestVideoFrameCallback(check);
      }
      v.requestVideoFrameCallback(check);
    })`,5000);
    assert.equal(proof,true);
    return value.id;
  }
  const root=await playing();
  const firstBeat=transitions.find(x=>x.id===root&&x.operation==="heartbeat");
  assert.ok(firstBeat&&viewerPattern.exec(root)[1]===viewerPattern.exec(root)[2]);
  const initialHide=performance.now();
  await activate(other,target.targetId,ls);
  const hidden=await until(()=>transitions.find(x=>x.id===root&&x.source.startsWith("desktop_hidden:")),5000);
  await delay(Math.max(0,28000-(performance.now()-initialHide)));
  await activate(ls,first.id,other);
  const returned=await until(()=>transitions.find(x=>x.id===root&&x.at>hidden.at&&x.source.startsWith("desktop_visible:")),5000);
  assert.ok(returned.at-hidden.at>=27000&&returned.at-hidden.at<30000);
  assert.equal(await playing(),root);
  assert.ok(!leases.get(root).ended);
  await activate(other,target.targetId,ls);
  const hiddenAgain=await until(()=>transitions.find(x=>x.id===root&&x.at>returned.at&&x.source.startsWith("desktop_hidden:")),5000);
  const retired=await until(()=>event(root,"desktop_hidden_timeout"),37000);
  assert.ok(retired.at-hiddenAgain.at>=29000&&retired.at-hiddenAgain.at<37000);
  assert.equal((await state()).phase,"inactive");
  await activate(ls,first.id,other);
  const resumed=await playing(root);
  assert.equal(viewerPattern.exec(resumed)[1],viewerPattern.exec(root)[1]);
  // Check real frames well into the resumed window. An HTTP heartbeat,
  // frozen last frame or playback immediately after restart is insufficient.
  for(const offset of [90000,112000,132000,152000,166000]){
    await delay(Math.max(0,started+offset-performance.now()));
    assert.equal(await playing(null,6000),resumed);
    if(offset>100000)assert.ok(midFailureAt&&midRefresh);
  }
  console.log("COORDINATED_RESUMED_PROGRESS=PASS (five frame checks including recovery)");
  // The installed worker reads the overlay immediately upon expiry. Do
  // not hide a teardown race by waiting for a separate HTTP round trip.
  await until(async()=>(await state())?.phase==="expired",185000);
  const button=await ls.evaluate(`(()=>{const b=document.querySelector('[data-testid="desktop-livestream-restart"]');
    const c=document.querySelector("canvas[aria-hidden=true]");const v=document.getElementById("coordinated-video");
    if(!b||b.disabled||b.innerText.trim()!=="Start livestream"||!c||c.width!==2560||c.height!==1080||
      !v.paused||v.getAttribute("src"))return null;
    const r=b.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()`);
  assert.ok(button,"Actual last frame and restart overlay missing");
  await ls.send("Input.dispatchMouseEvent",{type:"mouseMoved",...button});
  await ls.send("Input.dispatchMouseEvent",{type:"mousePressed",...button,button:"left",buttons:1,clickCount:1});
  await ls.send("Input.dispatchMouseEvent",{type:"mouseReleased",...button,button:"left",buttons:0,clickCount:1});
  const absolute=await until(()=>event(resumed,"desktop_absolute_timeout"),5000);
  assert.ok(absolute.at-firstBeat.at>=177000&&absolute.at-firstBeat.at<=184000);
  const restarted=await playing(resumed);
  assert.notEqual(viewerPattern.exec(restarted)[1],viewerPattern.exec(root)[1]);
  assert.equal(viewerPattern.exec(restarted)[1],viewerPattern.exec(restarted)[2]);
  assert.equal(leases.size,3);
  assert.ok(deniedFragment&&refreshed,"restart recovery was not exercised");
  console.log("COORDINATED_DELAYED_RESTART_RECOVERY=PASS (synthetic local 503)");
  assert.equal(await ls.evaluate('Boolean(document.querySelector(\'[data-testid="desktop-livestream-restart"]\'))'),false);
  console.log("COORDINATED_LIVESTREAM_REAL_TAB_FIXTURE=PASS (synthetic HLS only; physical qualification=false)");
}finally{
  ls?.close();other?.close();
  if(child&&child.exitCode===null){
    child.kill("SIGTERM");
    for(let i=0;i<30&&child.exitCode===null;i++)await delay(100);
    if(child.exitCode===null){child.kill("SIGKILL");for(let i=0;i<30&&child.exitCode===null;i++)await delay(100);}
    assert.notEqual(child.exitCode,null,"Chromium retirement failed");
  }
  if(server)await new Promise(ok=>{server.close(ok);server.closeAllConnections();});
  await rm(folder,{recursive:true,force:true,maxRetries:5,retryDelay:200});
}
