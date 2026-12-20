"""Real Chromium regression of the machine-only fullscreen focus handoff.

Synthetic loopback canvas only: no actual RDP connection, root mapping,
credentials, physical qualification, gesture receipt or release authority.
This is the I416-C fixture using the deployed worker's exact CDP driver.
"""
import asyncio
import json
import os
import subprocess
import tempfile
import threading
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"client/runtime"))
from prove_clientflow_native_rdp_browser_start import ci_browser

from websockets.legacy.client import connect
from clientflow_runtime.native_rdp_qualification_worker import (
    page_server, wait_cdp, navigate_owned_page, confirm_owned_page, source_geometry, retire,
)
from clientflow_runtime.native_rdp_browser_exercise import Exercise
from clientflow_runtime.native_rdp_input_challenge import markers, ARM
from clientflow_runtime.browser_pixels import MAX_BASE64_BYTES

# Standalone synthetic fixture. No actual RDP, GTK challenge or job token.
SOURCE = (1280, 720)
MARKER = markers("0"*64)[0]
OUTER = """<!doctype html><meta charset=utf-8>
<style>
html,body{margin:0;width:100%;height:100%;overflow:hidden}
#panel{position:absolute;inset:30px;display:flex;flex-direction:column;background:black}
#panel:fullscreen{inset:0;width:100%;height:100%}
#controls{height:36px;flex:none;background:white}
iframe{flex:1;min-height:0;width:100%;border:0;display:block}
</style>
<section id="panel" data-clientflow-native-rdp-panel>
<div id="controls"><button id="full" aria-label="Fuldskærm">Fullscreen</button></div>
<iframe id="frame" title="ClientFlow Remote Desktop" src="/native-rdp/viewer.html"></iframe>
</section><script type="module" src="/outer.js"></script>"""
OUTER_JS = """
import {installQualificationRdpFocus} from "/focus.js";
let dispose=()=>{};
window.fixtureFocus=(enabled)=>{
 dispose();
 dispose=enabled?installQualificationRdpFocus(document,window):()=>{};
 return true;
};
const panel=document.getElementById('panel'), b=document.getElementById('full');
b.addEventListener('click',async()=>{
 if(document.fullscreenElement) await document.exitFullscreen();
 else await panel.requestFullscreen();
});
document.addEventListener('fullscreenchange',()=>{
 b.setAttribute('aria-label',document.fullscreenElement?'Afslut fuldskærm':'Fuldskærm');
});
"""
INNER = """<!doctype html><meta charset=utf-8>
<style>
html,body{margin:0;width:100%;height:100%;overflow:hidden}
#viewport{width:100%;height:100%;display:flex;overflow:auto}
#canvas{display:block;flex:none;margin:auto;outline:none}
</style>
<div id="status" hidden></div>
<div id="viewport"><canvas id="canvas" tabindex="0" width="1280" height="720"></canvas></div>
<script src="/inner.js"></script>"""
INNER_JS = """
const c=document.getElementById('canvas'),v=document.getElementById('viewport');
const ctx=c.getContext('2d');
const marker=MARKER_VALUE;
for(let i=0;i<24;i++){
 ctx.fillStyle=marker[i]==='0'?'rgb(192,32,32)':'rgb(32,32,192)';
 ctx.fillRect(i*c.width/24,0,c.width/24,c.height);
}
function fit(){
 const scale=Math.min(1,v.clientWidth/c.width,v.clientHeight/c.height);
 c.style.width=Math.floor(c.width*scale)+'px';
 c.style.height=Math.floor(c.height*scale)+'px';
}
new ResizeObserver(fit).observe(v);fit();
window.events=[];
window.resetFixture=()=>{window.events=[]};
for(const name of ['pointermove','pointerdown','pointerup','pointerleave','pointercancel']){
 c.addEventListener(name,e=>{
  if(window.events.length>=40)return;
  const r=c.getBoundingClientRect();
  window.events.push({kind:name,trusted:e.isTrusted,
   x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height,
   button:e.button,buttons:e.buttons,focused:document.hasFocus(),
   canvasFocused:document.activeElement===c});
 },{passive:true});
}
""".replace("MARKER_VALUE",json.dumps(MARKER))

async def evaluate(ex,expr):
    await ex.anchor()
    result=await ex.rpc("Runtime.evaluate",{
        "expression":expr,"returnByValue":True,"awaitPromise":True})
    if "exceptionDetails" in result:
        raise RuntimeError("Fixture evaluation failed")
    return result["result"]["value"]

async def wait_fixture_ready(ws,page,viewer,identity):
    # Outer navigation commits before the viewer iframe and module scripts
    # necessarily finish loading. Reuse the production worker's read-only,
    # bounded pre-mapping geometry preflight; do not retry an exercise or
    # relax its frame fence, input, or pixel checks.
    source,tree=await source_geometry(ws,page,viewer,identity=identity)
    if source!=SOURCE:
        raise ValueError("Unexpected focus fixture framebuffer")
    ex=Exercise(ws,page_url=page,viewer_url=viewer,source=SOURCE)
    ex.tree=tree
    async def ready():
        while True:
            result=await evaluate(ex,"""(() => {
              const f=document.getElementById('frame'), d=f?.contentDocument;
              return document.readyState==='complete' && d?.readyState==='complete'
                && typeof window.fixtureFocus==='function'
                && typeof f.contentWindow.resetFixture==='function'
                && Array.isArray(f.contentWindow.events);
            })()""")
            if result is True:
                await ex.anchor()
                return tree
            await asyncio.sleep(.1)
    return await asyncio.wait_for(ready(),timeout=5)


async def trial(ws,page,viewer,enabled,*,tree):
    ex=Exercise(ws,page_url=page,viewer_url=viewer,source=SOURCE)
    ex.tree=tree
    await ex.see(MARKER)
    assert await evaluate(ex,"window.fixtureFocus("+json.dumps(enabled)+")") is True
    await ex.click_control("fullscreen")
    await ex.see(MARKER,fullscreen=True)
    await ex.click_control("exit_fullscreen")
    await ex.see(MARKER)
    _,geometry=await ex.see(MARKER)
    ex.geometry=geometry

    before=await evaluate(ex,"(()=>{const d=document.getElementById('frame').contentDocument; d.defaultView.resetFixture(); return {documentFocus:d.hasFocus(),canvasFocus:d.activeElement.id==='canvas'}})()")
    middle=ex.point(geometry,ARM)
    await ex.mouse("mouseMoved",middle)
    await ex.mouse("mousePressed",middle,buttons=1,button="left",clickCount=1)
    await ex.mouse("mouseReleased",middle,button="left",clickCount=1)
    await asyncio.sleep(.2)
    events=await evaluate(ex,"document.getElementById('frame').contentWindow.events")
    clicks=[e for e in events if e["kind"] in {"pointerdown","pointerup"}]
    ok=(len(clicks)==2 and
        [e["kind"] for e in clicks]==["pointerdown","pointerup"] and
        all(e["trusted"] and abs(e["x"]-.5)<=.045 and
            abs(e["y"]-.5)<=.09 and e["button"]==0 for e in clicks) and
        [e["buttons"] for e in clicks]==[1,0])
    fully_focused=(ok and before["documentFocus"] is True and before["canvasFocus"] is True
                   and all(e["focused"] is True and e["canvasFocused"] is True for e in clicks))
    print("FOCUS_FIXTURE="+("enabled" if enabled else "control"),
          "EVENT_PAIR="+str(ok),"FOCUSED="+str(fully_focused),flush=True)
    if enabled:
        assert fully_focused, "First real CDP click must be focused on both down and up"
    return fully_focused

async def main():
    chrome=ci_browser(None)
    bodies={
        "/qualification.html":OUTER.encode(),
        "/outer.js":OUTER_JS.encode(),
        "/native-rdp/viewer.html":INNER.encode(),
        "/inner.js":INNER_JS.encode(),
        "/focus.js":(ROOT/"frontend/src/qualification/nativeRdpFocus.mjs").read_bytes(),
    }
    server=page_server(bodies)
    server.ws_origin="ws://localhost:1"
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    origin=f"http://localhost:{server.server_port}"
    page=origin+"/qualification.html"
    viewer=origin+"/native-rdp/viewer.html"
    try:
        with tempfile.TemporaryDirectory(prefix="clientflow-fixture-") as directory:
            root=Path(directory)
            for name in ("config","cache","data","home"):
                (root/name).mkdir(mode=0o700)
            profile=root/"profile"
            env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(root/"home"),
                 "XDG_CONFIG_HOME":str(root/"config"),
                 "XDG_CACHE_HOME":str(root/"cache"),
                 "XDG_DATA_HOME":str(root/"data")}
            process=subprocess.Popen(
                [str(chrome),"--no-sandbox","--no-proxy-server",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                 "--headless=new","--disable-gpu",
                 "--disable-dev-shm-usage","--disable-background-networking",
                 "--disable-component-update","--disable-sync","--disable-breakpad",
                 "--no-first-run","--no-default-browser-check",
                 "--window-size=1600,1080","--remote-debugging-address=127.0.0.1",
                 "--remote-debugging-port=0",f"--user-data-dir={profile}","about:blank"],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,env=env,start_new_session=True,close_fds=True)
            try:
                url=await wait_cdp(process,profile,"about:blank",startup_timeout=60)
                async with connect(url,open_timeout=2,close_timeout=1,
                                   max_size=MAX_BASE64_BYTES+65536) as ws:
                    identity=await navigate_owned_page(ws,page)
                    assert await wait_cdp(process,profile,page,startup_timeout=60)==url
                    await confirm_owned_page(ws,page,identity)
                    tree=await wait_fixture_ready(ws,page,viewer,identity)
                    print("FOCUS_FIXTURE_FRAME_AND_SCRIPTS_READY=PASS",flush=True)
                    control=corrected=0
                    for i in range(4):
                        control+=int(await asyncio.wait_for(trial(ws,page,viewer,False,tree=tree),16))
                        corrected+=int(await asyncio.wait_for(trial(ws,page,viewer,True,tree=tree),16))
                    print(f"FOCUS_ORIGINAL_CONTROL={control}/4")
                    assert corrected==4
                    print("NATIVE_RDP_QUALIFICATION_FOCUS_CHROMIUM=4/4_PASS")
            finally:
                retire(process)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

if __name__=="__main__":
    if os.environ.get("GITHUB_ACTIONS")!="true":
        raise SystemExit("Synthetic browser proof is hosted-CI only")
    asyncio.run(asyncio.wait_for(main(),timeout=180))
    print("FOCUS_FIXTURE_ONLY_NO_PHYSICAL_PROOF")
