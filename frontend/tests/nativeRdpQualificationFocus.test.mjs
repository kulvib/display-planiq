import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {installQualificationRdpFocus} from "../src/qualification/nativeRdpFocus.mjs";

function fixture(overrides={}) {
  const callbacks=new Map(), listeners=new Map(), calls=[];
  let next=0;
  let doc;
  const canvas={isConnected:true,tabIndex:0,focus(opts){
    calls.push(opts); doc.activeElement=frame; inner.activeElement=canvas;
    inner.focused=true;
  }};
  const inner={URL:"http://localhost:12345/native-rdp/viewer.html",
    visibilityState:"visible",readyState:"complete",activeElement:null,focused:false,
    hasFocus(){return this.focused;},
    querySelectorAll(){return [canvas];},
    getElementById(){return {hidden:true};}};
  const frame={isConnected:true,contentDocument:inner,getAttribute(){return "/native-rdp/viewer.html";}};
  const panel={isConnected:true,contains(node){return node===frame;}};
  doc={URL:"http://localhost:12345/qualification.html",
    visibilityState:"visible",fullscreenElement:null,activeElement:null,
    querySelectorAll(selector){return selector.startsWith("iframe")?[frame]:[panel];},
    addEventListener(name,fn){listeners.set(name,fn);},
    removeEventListener(name,fn){assert.equal(listeners.get(name),fn);listeners.delete(name);},
    ...overrides};
  const view={crossOriginIsolated:true,
    requestAnimationFrame(fn){callbacks.set(++next,fn);return next;},
    cancelAnimationFrame(id){callbacks.delete(id);}};
  const emit=()=>listeners.get("fullscreenchange")?.();
  const enter=()=>{doc.fullscreenElement=panel;emit();};
  const leave=()=>{doc.fullscreenElement=null;emit();};
  const tick=()=>{for(const [id,fn] of [...callbacks]){callbacks.delete(id);fn();}};
  const loseFocus=()=>{doc.activeElement=null;inner.activeElement=null;inner.focused=false;};
  return {doc,view,canvas,inner,frame,panel,calls,listeners,callbacks,enter,leave,tick,loseFocus,emit};
}

test("actual fullscreen exit restores the exact admitted iframe canvas before input",()=>{
  const f=fixture(), dispose=installQualificationRdpFocus(f.doc,f.view);
  f.enter();assert.equal(f.calls.length,0);
  f.leave();assert.deepEqual(f.calls,[{preventScroll:true}]);
  assert.equal(f.doc.activeElement,f.frame);
  assert.equal(f.inner.activeElement,f.canvas);
  f.tick();f.tick();assert.equal(f.calls.length,1);assert.equal(f.callbacks.size,0);
  dispose();assert.equal(f.listeners.size,0);
});

test("bounded post-exit reconciliation handles browser restoring toolbar focus",()=>{
  const f=fixture();
  installQualificationRdpFocus(f.doc,f.view);
  f.enter();f.leave();f.loseFocus();f.tick();
  assert.equal(f.inner.activeElement,f.canvas);
  f.loseFocus();f.tick();
  assert.equal(f.inner.activeElement,f.canvas);
  f.loseFocus();f.tick();assert.equal(f.calls.length,3);assert.equal(f.callbacks.size,0);
});

test("unrelated fullscreen, exit without entry and ordinary page never transfer focus",()=>{
  let f=fixture();installQualificationRdpFocus(f.doc,f.view);
  f.leave();f.doc.fullscreenElement={isConnected:true};f.emit();f.leave();
  assert.equal(f.calls.length,0);assert.equal(f.callbacks.size,0);
  for(const URL of ["https://display.planiq.dk/qualification.html",
      "http://localhost:12345/other.html","http://localhost:12345/qualification.html?x=1",
      "http://localhost:12345/qualification.html#x"]) {
    f=fixture({URL});installQualificationRdpFocus(f.doc,f.view);f.enter();f.leave();
    assert.equal(f.calls.length,0);assert.equal(f.listeners.size,0);
  }
  f=fixture();f.view.crossOriginIsolated=false;
  installQualificationRdpFocus(f.doc,f.view);assert.equal(f.listeners.size,0);
});

test("replacement document or canvas, foreign frame, hidden/unfinished surface deny focus",()=>{
  for(const alter of [
    f=>{f.frame.contentDocument={...f.inner};},
    f=>{f.inner.querySelectorAll=()=>[{...f.canvas}];},
    f=>{f.inner.URL="http://localhost:12345/another.html";},
    f=>{f.inner.visibilityState="hidden";},
    f=>{f.inner.readyState="loading";},
    f=>{f.frame.getAttribute=()=>"/untrusted.html";},
    f=>{f.inner.getElementById=()=>({hidden:false});},
    f=>{f.doc.querySelectorAll=()=>[];},
    f=>{f.canvas.isConnected=false;},
    f=>{f.doc.visibilityState="hidden";}
  ]) {
    const f=fixture();installQualificationRdpFocus(f.doc,f.view);
    f.enter();alter(f);f.leave();f.tick();assert.equal(f.calls.length,0);
  }
});

test("cleanup, new fullscreen and frame replacement cancel pending reconciliation",()=>{
  for(const alter of [
    (f,dispose)=>dispose(),
    f=>f.enter(),
    f=>{f.inner.querySelectorAll=()=>[{...f.canvas}];}
  ]) {
    const f=fixture(),dispose=installQualificationRdpFocus(f.doc,f.view);
    f.enter();f.leave();f.loseFocus();alter(f,dispose);f.tick();f.tick();
    assert.equal(f.calls.length,1);assert.equal(f.callbacks.size,0);
    dispose();
  }
});

test("only admitted machine entry installs the focus controller",()=>{
  const entry=readFileSync(new URL("../src/qualification/nativeRdp.jsx",import.meta.url),"utf8");
  const ordinary=readFileSync(new URL("../src/pages/clientdetailspage/remotedesktop/NativeRdpViewer.jsx",import.meta.url),"utf8");
  assert.match(entry,/useEffect\(\(\)=>installQualificationRdpFocus\(document,window\),\[\]\)/);
  assert.doesNotMatch(ordinary,/installQualificationRdpFocus/);
});
