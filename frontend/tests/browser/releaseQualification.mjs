// Executable browser regression of the real React components against
// strictly isolated synthetic API fixtures. Never physical release evidence.
import React from "react";
import {createRoot} from "react-dom/client";
import {ThemeProvider} from "@mui/material/styles";
import CssBaseline from "@mui/material/CssBaseline";
import theme from "../../src/theme.js";
import ClientFlowReleaseAdministration from "../../src/pages/adminpages/ClientFlowReleaseAdministration.jsx";
import ClientFlowSelectedRollback from "../../src/pages/adminpages/ClientFlowSelectedRollback.jsx";
import {setAuthToken,clearAuthToken,apiUrl} from "../../src/api/api.js";
import LivestreamFullscreenViewport from "../../src/pages/clientdetailspage/LivestreamFullscreenViewport.jsx";
import { toggleLivestreamFullscreen } from "../../src/pages/clientdetailspage/livestreamViewport.mjs";

const rootNode=document.getElementById("root");
const result=document.getElementById("result");
const root=createRoot(rootNode);
const done=[];
const failures=[];
window.addEventListener("error",event=>failures.push(event.message||"uncaught error"));
window.addEventListener("unhandledrejection",()=>failures.push("unhandled promise rejection"));
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function require(condition,reason){if(!condition)throw new Error(reason);}
async function until(fn,reason,timeout=12000){
  const deadline=performance.now()+timeout;
  do{
    const value=fn();
    if(value)return value;
    await sleep(50);
  }while(performance.now()<deadline);
  throw new Error(reason);
}
function visible(el){return !!el&&el.getBoundingClientRect().width>0&&el.getBoundingClientRect().height>0&&
  getComputedStyle(el).visibility!=="hidden"&&getComputedStyle(el).display!=="none";}
function findText(selector,pattern,scope=document){
  return [...scope.querySelectorAll(selector)].find(el=>visible(el)&&pattern.test(el.innerText?.trim()||""));
}
// Match the explicit accessible control name. Verify the real ARIA region
// relationship, visible title, expanded state and region, not MUI CSS classes.
function accordion(pattern,scope=document){
  const matches=[...scope.querySelectorAll('[aria-expanded][aria-controls][aria-label]')].filter(el=>
    visible(el)&&(el.tagName==="BUTTON"||el.getAttribute("role")==="button")&&
    pattern.test(el.getAttribute("aria-label")||""));
  require(matches.length<=1,"Ambiguous accordion title");
  return matches[0];
}
async function expandAccordion(pattern,scope,reason){
  const el=await until(()=>accordion(pattern,scope),reason);
  const title=el.getAttribute("aria-label");
  require(el.id&&el.innerText.includes(title),reason+" visible title differs");
  const region=document.getElementById(el.getAttribute("aria-controls"));
  require(region&&region.getAttribute("role")==="region"&&region.getAttribute("aria-labelledby")===el.id,
    reason+" region binding differs");
  if(el.getAttribute("aria-expanded")!=="true")el.click();
  await until(()=>el.getAttribute("aria-expanded")==="true"&&visible(region),
    reason+" did not expand");
  return region;
}
const button=(text,scope=document)=>findText("button",new RegExp("^"+text+"$"),scope);
const update=()=>document.querySelector('section[aria-label="Opdatering"]');
const rollback=()=>document.querySelector('section[aria-label="Rollback"]');
const text=()=>rootNode.innerText;
function mark(name){require(!failures.length,"Unexpected browser runtime error");done.push(name);result.dataset.stage=name;console.log("CHECK_PASS "+name);}
function render(component,props={}){
  root.render(React.createElement(ThemeProvider,{theme},React.createElement(CssBaseline),React.createElement(component,props)));
}
function field(scope,label){
  return [...scope.querySelectorAll("input")].find(el=>el.labels&&[...el.labels].some(l=>l.innerText.trim()===label));
}
async function setInput(el,value){
  require(!!el,"Input missing");
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(el,value);
  el.dispatchEvent(new Event("input",{bubbles:true}));
  await sleep(100);
}
async function choose(scope,label,option){
  const combo=await until(()=>[...scope.querySelectorAll('[role="combobox"]')].find(el=>
    (el.getAttribute("aria-labelledby")||"").split(/\s+/).some(id=>document.getElementById(id)?.innerText.trim()===label)),label+" missing");
  combo.dispatchEvent(new MouseEvent("mousedown",{bubbles:true,cancelable:true,button:0}));
  const choice=await until(()=>findText('[role="option"]',option),label+" option missing");
  choice.click();
  await sleep(100);
}
async function transition(state){
  const response=await fetch("/__qualification/transition/"+state,{method:"POST"});
  require(response.ok,"Synthetic transition refused");
}
function ZoomFixture(){
  const containerRef=React.useRef(null),videoRef=React.useRef(null);
  React.useEffect(()=>{
    const canvas=document.createElement("canvas");
    canvas.width=2560;canvas.height=1080;
    const ctx=canvas.getContext("2d");
    let n=0;
    const paint=()=>{ctx.fillStyle=n++%2?"#135780":"#782135";ctx.fillRect(0,0,2560,1080);};
    paint();
    const stream=canvas.captureStream(10);
    const video=videoRef.current;
    video.srcObject=stream;
    video.play().catch(()=>{});
    const timer=setInterval(paint,100);
    return ()=>{clearInterval(timer);stream.getTracks().forEach(track=>track.stop());};
  },[]);
  return React.createElement("div",null,
    React.createElement("button",{id:"zoom-enter-fullscreen",type:"button",
      onClick:()=>{void toggleLivestreamFullscreen(containerRef.current,videoRef.current).then(entered=>{
        require(entered,"Element fullscreen unavailable");
      }).catch(error=>{result.dataset.zoomFullscreenError=String(error?.name||"Error");});}},
      "Enter actual fullscreen"),
    React.createElement("div",{ref:containerRef,id:"zoom-fixture",style:{width:640,height:360,background:"#000"}},
      React.createElement(LivestreamFullscreenViewport,{containerRef,videoRef,mediaKey:"synthetic-geometry"},
        React.createElement("video",{ref:videoRef,muted:true,playsInline:true,style:{width:"100%",height:"100%",display:"block"}}))));
}
async function proveLivestreamZoom(){
  render(ZoomFixture);
  const video=await until(()=>{
    const el=document.querySelector("#zoom-fixture video");
    return el?.videoWidth===2560 && el.videoHeight===1080 && el.readyState>=2 && el;
  },"Synthetic video not decoded");
  const stream=video.srcObject;
  result.dataset.stage="livestream_zoom_fullscreen_ready";
  await until(()=>{
    require(!result.dataset.zoomFullscreenError,"Actual fullscreen failed: "+result.dataset.zoomFullscreenError);
    return document.fullscreenElement?.id==="zoom-fixture" && document.querySelector('[aria-label="Zoomniveau"]');
  },"Actual fullscreen toolbar missing");
  const viewport=document.querySelector('[data-testid="livestream-zoom-viewport"]');
  const sameVideo=()=>document.querySelector("#zoom-fixture video")===video && video.srcObject===stream &&
    video.videoWidth===2560 && video.videoHeight===1080;
  const size=()=>({w:Math.round(video.getBoundingClientRect().width),h:Math.round(video.getBoundingClientRect().height)});
  const exact=async(w,h)=>until(()=>{const actual=size();return actual.w===w&&actual.h===h;},"Zoom geometry differs: "+w+"x"+h);
  const native=await until(()=>{const el=button("1:1");return el&&!el.disabled&&el;},"Native zoom unavailable");
  native.click();
  await exact(2560,1080);
  require(sameVideo(),"Native mode replaced video or changed its source");
  require(viewport.scrollWidth>=2560,"Native oversize pixels clipped");
  viewport.scrollLeft=viewport.scrollWidth;
  require(viewport.scrollLeft+viewport.clientWidth>=viewport.scrollWidth-2,"Right edge unreachable");
  const select=document.querySelector('[aria-label="Zoomniveau"]');
  const chooseZoom=async n=>{
    select.value=String(n);
    select.dispatchEvent(new Event("change",{bubbles:true}));
    await exact(2560*n/100,1080*n/100);
    require(sameVideo(),"Zoom changed video identity");
  };
  await chooseZoom(50);
  await chooseZoom(200);
  viewport.scrollTop=viewport.scrollHeight;
  require(viewport.scrollTop+viewport.clientHeight>=viewport.scrollHeight-2,"Bottom edge unreachable");
  button("Tilpas").click();
  await until(()=>size().w<=viewport.clientWidth&&size().h<=viewport.clientHeight&&size().w<=2560,
    "Fit does not fit without upscaling");
  require(getComputedStyle(video).objectFit==="contain","Video proportions not preserved");
  require(sameVideo(),"Fit replaced source");
  document.querySelector('[aria-label="Afslut fuldskærm"]').click();
  await until(()=>!document.fullscreenElement&&!document.querySelector('[aria-label="Zoomniveau"]'),"Fullscreen not exited");
  require(sameVideo(),"Exit replaced the video or source");
  mark("livestream_fullscreen_native_zoom_fit_scroll_same_video");
}
async function run(){
  require(location.hostname==="127.0.0.1"&&apiUrl==="","Only isolated same-origin fixture allowed");
  result.dataset.stage="mounting";
  setAuthToken("synthetic-browser-only-not-a-real-credential");
  rootNode.style.width="1200px";
  rootNode.style.maxWidth="100%";
  rootNode.style.margin="0 auto";
  render(ClientFlowReleaseAdministration);
  await until(()=>text().includes("Automatisk status aktiv")&&update()&&rollback(),"Release UI not rendered");
  require(document.querySelectorAll('section[aria-label="Opdatering"]').length===1&&
    document.querySelectorAll('section[aria-label="Rollback"]').length===1,"Duplicate action panel");
  require(!text().includes("Fysisk releaseaccept")&&!text().includes("Tekniske releasekontroller")&&
    !text().includes("Tekniske rollbackkontroller"),"Technical controls in ordinary administration");
  require(text().includes("Handlingsstatus")&&text().includes("Aktive opdateringer (0)")&&
    text().includes("Aktive rollbacks (0)"),"Shared action status missing");
  mark("ordinary_two_actions_and_status");
  const a=update().getBoundingClientRect(),b=rollback().getBoundingClientRect();
  require(Math.abs(a.top-b.top)<3&&Math.abs(a.width-b.width)<3&&a.right<b.left&&
    parseFloat(getComputedStyle(update()).borderTopWidth)>=1&&parseFloat(getComputedStyle(rollback()).borderTopWidth)>=1,
    "Wide layout or panel borders differ");
  rootNode.style.width="375px";
  await until(()=>rollback().getBoundingClientRect().top>=update().getBoundingClientRect().bottom-1,"Narrow panels did not stack");
  require(rootNode.scrollWidth<=rootNode.clientWidth+3,"Narrow release layout overflows");
  rootNode.style.width="1200px";
  mark("wide_narrow_responsive_layout");
  result.dataset.stage="client_selection";
  const selectionRegion=await expandAccordion(/^Vælg klienter(?: \(\d+\))?$/,update(),"Selection accordion missing");
  await until(()=>visible(field(selectionRegion,"Målversion")),"Target field not visible");
  const target=await until(()=>field(update(),"Målversion"),"Target field missing");
  require(target.readOnly&&target.value==="ClientFlow 9.8.7"&&
    [...update().querySelectorAll("input")].filter(el=>el.labels&&[...el.labels].some(l=>l.innerText.trim()==="Målversion")).length===1,
    "Target must be a single read-only field");
  const select=await until(()=>{const el=button("Vælg alle viste klienter",update());return el&&!el.disabled&&el;},"Selection not enabled");
  select.click();
  await until(()=>update().innerText.includes("2 / 25 valgt"),"Initial selection differs");
  result.dataset.stage="organization_filter";
  await choose(update(),"Organisation",/^Synthetic A$/);
  await until(()=>update().innerText.includes("0 / 25 valgt")&&!update().innerText.includes("Synthetic Beta"),"Organization selection not reset");
  result.dataset.stage="client_search";
  const search=await until(()=>field(update(),"Søg klient"),"Search field missing");
  await setInput(search,"no-match");
  await until(()=>update().innerText.includes("Ingen klienter matcher"),"Search did not filter");
  await setInput(search,"Alpha");
  await until(()=>update().innerText.includes("Synthetic Alpha"),"Search did not restore client");
  const checkbox=await until(()=>[...update().querySelectorAll('input[type="checkbox"]')].find(el=>!el.disabled),"Selectable client missing");
  checkbox.click();
  await until(()=>update().innerText.includes("1 / 25 valgt"),"Client selection missing");
  mark("organization_search_and_single_target");
  result.dataset.stage="review_confirmation";
  const review=await until(()=>{const el=button("Gennemgå opdatering",update());return el&&!el.disabled&&el;},"Review button unavailable");
  review.click();
  const dialog=await until(()=>{const el=document.querySelector('[role="dialog"]');return visible(el)&&el.innerText.includes("Bekræft ClientFlow-opdatering")&&el;},"Confirmation dialog missing");
  require(dialog.innerText.includes("Synthetic Alpha")&&!dialog.innerText.includes("Synthetic Beta")&&
    button("Bestil opdatering",dialog)?.disabled===true,"Confirmation scope/password gate differs");
  button("Tilbage",dialog).click();
  await until(()=>!visible(document.querySelector('[role="dialog"]')),"Dialog did not close");
  mark("exact_review_and_password_gate");
  result.dataset.stage="update_receipt_recovery";
  const updateReview=await until(()=>{const el=button("Gennemgå opdatering",update());return el&&!el.disabled&&el;},"Second update review unavailable");
  updateReview.click();
  const updateDialog=await until(()=>{const el=document.querySelector('[role="dialog"]');return visible(el)&&el.innerText.includes("Bekræft ClientFlow-opdatering")&&el;},"Update receipt dialog missing");
  await setInput(field(updateDialog,"Genbekræft din adgangskode"),"synthetic-test-only");
  const order=await until(()=>{const el=button("Bestil opdatering",updateDialog);return el&&!el.disabled&&el;},"Synthetic order not enabled");
  order.click();
  await until(()=>update().innerText.includes("Kvittering genfundet.")&&!visible(document.querySelector('[role="dialog"]')),"Update receipt not reconciled");
  require(localStorage.getItem("clientflow.pending-order.v1.808")===null,"Update receipt locator not cleared");
  mark("update_exact_order_and_receipt_recovery");
  result.dataset.stage="combined_history";
  const historyRegion=await expandAccordion(/^Afsluttede handlinger · historik$/,document,"History accordion missing");
  await until(()=>historyRegion.innerText.includes("Kilde: Lokal")&&historyRegion.innerText.includes("Verificeret version: 9.8.6"),"Unified rollback history missing");
  mark("rendered_update_and_rollback_history");
  result.dataset.stage="fleet_100_selection";
  // A real rendered fleet, with no external API or production authorization.
  await choose(update(),"Organisation",/^Alle organisationer$/);
  await setInput(field(update(),"Søg klient"),"");
  await transition("fleet");
  await until(()=>update().innerText.includes("100 af 100 viste kan gennemgås")&&
    update().innerText.includes("0 / 100 valgt"),"Fleet inventory did not refresh");
  const fleetSelect=await until(()=>{const el=button("Vælg alle viste klienter",update());return el&&!el.disabled&&el;},"Fleet selection disabled");
  fleetSelect.click();
  await until(()=>update().innerText.includes("100 / 100 valgt"),"100-client selection missing");
  require(update().querySelectorAll('input[type="checkbox"]:checked').length===100,"100-client checkbox scope differs");
  const fleetReview=await until(()=>{const el=button("Gennemgå opdatering",update());return el&&!el.disabled&&el;},"Fleet review unavailable");
  fleetReview.click();
  const fleetDialog=await until(()=>{const el=document.querySelector('[role="dialog"]');return visible(el)&&el.innerText.includes("100 klienter")&&el;},"100-client review missing");
  require(fleetDialog.innerText.includes("Fleet 001")&&fleetDialog.innerText.includes("Fleet 100")&&
    button("Bestil opdatering",fleetDialog)?.disabled===true,"Fleet review scope or password fence differs");
  await setInput(field(fleetDialog,"Genbekræft din adgangskode"),"synthetic-test-only");
  await until(()=>!button("Bestil opdatering",fleetDialog)?.disabled,"Synthetic confirmation did not enable");
  // Deliberately keep the revision unchanged to exercise the exact cap
  // fence independently of the existing revision fence.
  await transition("fleet_reduced");
  await until(()=>!visible(document.querySelector('[role="dialog"]'))&&
    update().innerText.includes("0 / 25 valgt")&&
    update().innerText.includes("gennemgå bestillingen igen"),"Stale fleet review or over-limit selection survived");
  require(update().querySelectorAll('input[type="checkbox"]:checked').length===0,"Stale subset remained selected");
  const limited=await until(()=>{const el=button("Vælg op til 25",update());return el&&!el.disabled&&el;},"Reduced cap selection unavailable");
  limited.click();
  await until(()=>update().innerText.includes("25 / 25 valgt"),"Reduced cap not enforced");
  require(update().querySelectorAll('input[type="checkbox"]:checked').length===25&&limited.disabled,
    "Reduced fleet cap permitted excess selection");
  await choose(update(),"Organisation",/^Fleet Org 4$/);
  await until(()=>update().innerText.includes("0 / 25 valgt")&&
    update().innerText.includes("25 af 25 viste kan gennemgås"),"Organization change did not reset fleet selection");
  require(!update().innerText.includes("Fleet 001")&&update().innerText.includes("Fleet 100"),
    "Fleet organization leaked outside the selected scope");
  mark("fleet_100_selection_and_live_cap_reduction");
  result.dataset.stage="closed_policy";
  await transition("closed");
  await until(()=>update()?.innerText.includes("Opdatering er ikke frigivet i øjeblikket"),"Realtime closed state not rendered");
  require(!button("Gennemgå opdatering",update())||button("Gennemgå opdatering",update()).disabled,
    "Closed release remains orderable");
  mark("realtime_closed_policy_blocks_order");
  result.dataset.stage="invalid_snapshot";
  await transition("invalid");
  await until(()=>text().includes("Release- og klientdata er ikke verificeret. Alle handlinger er spærret."),"Invalid inventory not rejected");
  require(!update()&&!rollback(),"Unverified action panels remain mounted");
  mark("invalid_snapshot_fail_closed");
  // Exercise the selected rollback component separately, using a distinct
  // synthetic client and a bounded synthetic inventory response.
  result.dataset.stage="rollback_inventory";
  const selected={id:9003,organization_id:31,reported_version:"9.8.7"};
  const changed=()=>{};
  const renderRollback=available=>render(ClientFlowSelectedRollback,{selected,
    actorId:808,revision:7,available,onChanged:changed});
  renderRollback(true);
  await until(()=>text().includes("Rollbackversion"),"Automatic rollback inventory missing");
  require(!button("Hent rollbackversioner"),"Manual rollback inventory must not be required");
  await choose(rootNode,"Rollbackversion",/^9\.8\.6 · Server \+ Lokal$/);
  await until(()=>text().includes("Hentes fra Server."),"Server-first rule not rendered");
  require(button("Rollback")?.disabled===true,"Rollback without confirmation enabled");
  await choose(rootNode,"Rollbackversion",/^9\.8\.5 · Lokal$/);
  await until(()=>text().includes("Installeres fra klientens lokale lager."),"Local-only source not rendered");
  require(button("Rollback")?.disabled===true,"Local rollback without confirmation enabled");
  await choose(rootNode,"Rollbackversion",/^9\.8\.4 · Lokal · Server ikke verificeret · Ikke frigivet$/);
  await until(()=>text().includes("Installationskilden er ikke verificeret."),"Unverified Server source was not blocked");
  require(!button("Rollback"),"Unverified release has order button");
  mark("rendered_server_first_local_only_and_unverified_rollback");
  // A temporary loss of verified live status must invalidate the review
  // even when the policy revision and client are unchanged.
  await choose(rootNode,"Rollbackversion",/^9\.8\.5 · Lokal$/);
  await setInput(field(rootNode,"Begrundelse"),"synthetic rollback");
  await setInput(field(rootNode,"Genbekræft adgangskode"),"synthetic-test-only");
  const check=await until(()=>rootNode.querySelector('input[type="checkbox"]'),"Rollback confirmation missing");
  check.click();
  await until(()=>!button("Rollback")?.disabled&&button("Rollback"),"Rollback review not enabled");
  renderRollback(false);
  await until(()=>!button("Rollback")&&!field(rootNode,"Genbekræft adgangskode"),"Closed live status retained rollback review");
  renderRollback(true);
  await until(()=>field(rootNode,"Rollbackversion")||text().includes("Rollbackversion"),"Fresh rollback inventory missing");
  await choose(rootNode,"Rollbackversion",/^9\.8\.5 · Lokal$/);
  require(field(rootNode,"Genbekræft adgangskode")?.value===""&&
    field(rootNode,"Begrundelse")?.value===""&&button("Rollback")?.disabled===true,
    "Rollback review/password survived lost live status");
  mark("rollback_live_status_invalidates_review");
  async function submitRollback(version,pattern){
    if(!field(rootNode,"Genbekræft adgangskode")) await choose(rootNode,"Rollbackversion",pattern);
    await setInput(field(rootNode,"Begrundelse"),"synthetic rollback");
    await setInput(field(rootNode,"Genbekræft adgangskode"),"synthetic-test-only");
    const box=await until(()=>rootNode.querySelector('input[type="checkbox"]'),"Rollback confirmation missing");
    box.click();
    const send=await until(()=>{const el=button("Rollback");return el&&!el.disabled&&el;},"Rollback order not enabled");
    send.click();
    await until(()=>text().includes("Rollback bestilt.")&&localStorage.getItem("clientflow.selected.rollback.v1.808")===null,
      "Rollback receipt not reconciled: "+version);
  }
  await submitRollback("local",/^9\.8\.5 · Lokal$/);
  mark("rollback_local_exact_order_and_receipt_recovery");
  // Remount the component to acquire a new inventory, not reuse the old survey.
  renderRollback(false);
  await until(()=>!text().includes("Rollback bestilt."),"Rollback review did not reset");
  renderRollback(true);
  await until(()=>text().includes("Rollbackversion"),"Server rollback inventory missing");
  await submitRollback("server",/^9\.8\.6 · Server \+ Lokal$/);
  mark("rollback_server_exact_order_and_receipt_recovery");
  await proveLivestreamZoom();
  root.unmount();
  clearAuthToken();
  result.dataset.state="passed";
  result.textContent=JSON.stringify({scope:"isolated_synthetic_browser",checks:done,physical_acceptance:false});
}
run().catch(error=>{
  result.dataset.state="failed";
  result.textContent=JSON.stringify({scope:"isolated_synthetic_browser",checks:done,error:String(error.message||error),physical_acceptance:false});
});
