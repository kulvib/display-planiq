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
import useDesktopLivestreamSession from "../../src/pages/clientdetailspage/useDesktopLivestreamSession.js";
import DesktopLivestreamRestartOverlay from "../../src/pages/clientdetailspage/DesktopLivestreamRestartOverlay.jsx";
import {rememberLivestreamFrame} from "../../src/pages/clientdetailspage/livestreamBrowserTiming.mjs";
import ClientDetailsInfoSection from "../../src/pages/clientdetailspage/ClientDetailsInfoSection.jsx";
import ClientDetailsActionsSection from "../../src/pages/clientdetailspage/ClientDetailsActionsSection.jsx";
import {AuthProvider,useAuth} from "../../src/auth/AuthProvider.jsx";
import {MemoryRouter} from "react-router-dom";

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
// Test-only wall clock and visibility driver. Actual Chromium, React hooks,
// decoded canvas media and overlay, but deliberately NOT a live client or RD.
// Headless tabs do not reliably produce real visibility transitions.
const sessionRetirements=[];
function DesktopSessionFixture(){
  const videoRef=React.useRef(null);
  const [frame,setFrame]=React.useState(null);
  const session=useDesktopLivestreamSession(true,9003,true,reason=>{
    sessionRetirements.push(reason);
    if(reason==="desktop_absolute_timeout")
      setFrame(previous=>rememberLivestreamFrame(videoRef.current,previous));
  });
  const [lease,setLease]=React.useState("");
  React.useEffect(()=>{
    const canvas=document.createElement("canvas");
    canvas.width=640;canvas.height=270;
    const context=canvas.getContext("2d");
    let n=0;
    const paint=()=>{
      context.fillStyle=n++%2?"#ce2356":"#1648bf";
      context.fillRect(0,0,320,270);
      context.fillStyle="#12c890";context.fillRect(320,0,320,270);
    };
    paint();
    const stream=canvas.captureStream(10);
    const video=videoRef.current;
    video.srcObject=stream;
    video.play().catch(()=>{});
    const timer=setInterval(paint,100);
    return ()=>{clearInterval(timer);stream.getTracks().forEach(track=>track.stop());};
  },[]);
  React.useEffect(()=>{
    if(session.active){
      setLease(session.viewerId());
      videoRef.current.play().catch(()=>{});
    }else{
      setLease("");
      videoRef.current.pause();
    }
  },[session.active,session.revision,session.viewerId]);
  return React.createElement("div",{id:"desktop-session-fixture",
    "data-active":String(session.active),"data-expired":String(session.expired),
    "data-lease":lease,style:{width:640,height:360,position:"relative",background:"#000"}},
    React.createElement("video",{ref:videoRef,muted:true,playsInline:true,
      style:{width:"100%",height:"100%",objectFit:"contain"}}),
    session.expired&&React.createElement(DesktopLivestreamRestartOverlay,{
      frame,onRestart:()=>{if(session.restart())setFrame(null);}
    }));
}
async function proveDesktopSession(){
  const realNow=Date.now;
  const ownVisibility=Object.getOwnPropertyDescriptor(document,"visibilityState");
  const baseline=realNow();
  let elapsed=0,visibility="visible";
  const setTime=(ms,state)=>{
    elapsed=ms;visibility=state;
    document.dispatchEvent(new Event("visibilitychange"));
  };
  const host=()=>document.getElementById("desktop-session-fixture");
  const lease=()=>host()?.dataset.lease;
  const active=()=>host()?.dataset.active==="true";
  const expired=()=>host()?.dataset.expired==="true";
  const overlay=()=>document.querySelector('[data-testid="desktop-livestream-restart"]');
  Date.now=()=>baseline+elapsed;
  Object.defineProperty(document,"visibilityState",{configurable:true,get:()=>visibility});
  try{
    sessionRetirements.length=0;
    render(DesktopSessionFixture);
    const first=await until(()=>active()&&lease(),"Desktop hook did not issue viewer");
    const video=await until(()=>{
      const v=host()?.querySelector("video");
      return v?.videoWidth===640&&v.videoHeight===270&&v.readyState>=2&&v;
    },"Synthetic desktop video did not decode");
    await until(()=>!video.paused,"Desktop playback did not start");
    const originalStream=video.srcObject;
    const geometry=()=>[host().clientWidth,host().clientHeight];
    const originalGeometry=geometry();
    setTime(1000,"hidden");
    setTime(30000,"hidden");
    await sleep(100);
    require(active()&&lease()===first&&!expired(),"29 second switch retired viewer");
    setTime(30000,"visible");
    await sleep(100);
    require(active()&&lease()===first&&video.srcObject===originalStream&&!overlay(),
      "Warm return replaced player or viewer");
    require(sessionRetirements.length===0,"Short visibility switch caused retirement");
    mark("desktop_hook_short_visibility_keeps_viewer");
    setTime(40000,"hidden");
    setTime(69000,"hidden");
    await sleep(100);
    require(active()&&lease()===first&&!expired(),"Hidden cutoff fired before 30 seconds");
    setTime(70000,"hidden");
    await until(()=>!active()&&!expired()&&lease()==="","Hidden timeout did not retire viewer");
    require(sessionRetirements.join(",")==="desktop_hidden_timeout"&&!overlay(),
      "Hidden timeout changed absolute expiration UI");
    setTime(71000,"visible");
    const second=await until(()=>active()&&lease()&&lease()!==first&&lease(),"Hidden return did not issue fresh lease");
    require(second.split("-").at(-2)===first.split("-").at(-2),"Hidden return renewed absolute viewing period");
    await until(()=>!video.paused&&video.readyState>=2,"Hidden return did not resume video");
    mark("desktop_hook_hidden_timeout_preserves_absolute_period");
    setTime(179000,"visible");
    await sleep(0);
    require(active()&&!expired(),"Absolute limit expired before 180 seconds");
    setTime(179999,"visible");
    await sleep(0);
    require(!expired(),"Absolute limit expired early");
    setTime(180000,"visible");
    await until(()=>expired()&&!active()&&overlay()&&host().querySelector("canvas"),
      "Absolute expiry did not render restart and last frame");
    require(sessionRetirements.join(",")==="desktop_hidden_timeout,desktop_absolute_timeout",
      "Absolute retirement differs");
    const button=overlay(),canvas=host().querySelector("canvas");
    require(button.innerText.trim()==="Start livestream"&&canvas.width===640&&canvas.height===270,
      "Restart or last-frame dimensions differ");
    const pixel=canvas.getContext("2d").getImageData(500,100,1,1).data;
    require(pixel[1]>100&&pixel[1]>pixel[0]&&pixel[1]>pixel[2],
      "Frozen frame does not contain decoded synthetic media");
    const rect=button.getBoundingClientRect(),area=host().getBoundingClientRect();
    require(Math.abs(rect.left+rect.width/2-area.left-area.width/2)<3&&
      Math.abs(rect.top+rect.height/2-area.top-area.height/2)<3,
      "Restart overlay is not centered");
    require(getComputedStyle(button).backgroundColor==="rgba(15, 23, 42, 0.82)",
      "Restart overlay opacity differs");
    require(JSON.stringify(geometry())===JSON.stringify(originalGeometry)&&
      !/countdown|nedtælling|sekunder tilbage/i.test(host().innerText),
      "Absolute expiry changed layout or displayed countdown");
    setTime(250000,"visible");
    await sleep(100);
    require(expired()&&!active()&&overlay()===button,"Expired session automatically restarted");
    button.click();
    const third=await until(()=>active()&&!expired()&&!overlay()&&lease()&&lease(),"Manual restart did not start a new viewing period");
    require(third.split("-").at(-2)!==first.split("-").at(-2),"Manual restart reused expired root identity");
    mark("desktop_hook_absolute_expiry_frozen_frame_explicit_restart");
  }finally{
    render(()=>null);
    await until(()=>!host(),"Desktop fixture did not retire");
    Date.now=realNow;
    if(ownVisibility)Object.defineProperty(document,"visibilityState",ownVisibility);
    else delete document.visibilityState;
  }
}

// Render the actual Control Room information panels under the normal AuthProvider
// and a strictly synthetic loopback auth/me response. No production credential,
// live client command, write endpoint or physical acceptance is involved.
const controlRoomInitial={
  id:9003,name:"Synthetic Current",organization_id:31,locality:"Synthetic room",
  client_version:"9.8.7",ubuntu_version:"26.04",state:"normal",uptime:"3600",
  kiosk_url:"https://synthetic.invalid/kiosk",browser_refresh_interval_sec:900,
  desktop_lockdown_enabled:true,desktop_lockdown_status:"applied",
  network_status:"ok",network_has_connection:true,active_network_type:"LAN",
  active_network_ip:"192.0.2.23",active_network_interface:"fixture0",
  diagnostics_updated_at:"2026-01-02T10:00:00Z",client_time_utc:"2026-01-02T10:00:00Z",
  ntp_enabled:true,ntp_synchronized:true,system_timezone:"Europe/Copenhagen",
  presence:{is_online:true,system:{is_online:true}},
  ubuntu_update_inventory:{state:"known",update_count:2,error:null},
  firmware:{supported:true,stale:false,error:null,update_count:1,update_available:true},
  service_clientflow_status:"active",service_calendar_status:"active",
  service_browser_guard_status:"active",service_remote_terminal_status:"active",
  service_admin_terminal_status:"active",service_remote_desktop_status:"active",
};
let controlRoomPatch=null;
function ControlRoomPanels(){
  const {user,loading}=useAuth();
  const [client,setClient]=React.useState(controlRoomInitial);
  React.useEffect(()=>{
    controlRoomPatch=patch=>setClient(previous=>({...previous,...patch}));
    return ()=>{controlRoomPatch=null;};
  },[]);
  if(loading||user?.role!=="superadmin")return null;
  return React.createElement(ClientDetailsInfoSection,{
    client,clientOnline:client.presence.is_online,markedDays:{},uptime:client.uptime,
    calendarLoading:false,clientflowDeployment:null,
  });
}
function ControlRoomFixture(){
  return React.createElement(MemoryRouter,null,
    React.createElement(AuthProvider,null,React.createElement(ControlRoomPanels)));
}
// Synthetic action callback deliberately never sends a real power command.
// Keep the actual rendered buttons, their permission and pending-state logic.
const powerRequests=[];
let powerPatch=null;
function PowerPanels(){
  const {user,loading}=useAuth();
  const [state,setState]=React.useState({clientState:"normal",displayPower:"on",
    chromeRunning:true,browserRequested:true,clientOnline:true,pendingChromeAction:"none"});
  React.useEffect(()=>{
    powerPatch=patch=>setState(previous=>({...previous,...patch}));
    return ()=>{powerPatch=null;};
  },[]);
  if(loading||user?.role!=="superadmin")return null;
  return React.createElement(ClientDetailsActionsSection,{
    clientId:9003,clientStatus:"approved",controlRoom:true,...state,
    handleClientAction:async action=>{
      powerRequests.push(action);
      setState(previous=>({...previous,pendingChromeAction:action}));
    },
    handleOpenTerminal:()=>{},handleOpenRemoteDesktop:()=>{},
  });
}
function PowerFixture(){
  return React.createElement(MemoryRouter,null,
    React.createElement(AuthProvider,null,React.createElement(PowerPanels)));
}
async function proveDisplayPower(){
  powerRequests.length=0;
  render(PowerFixture);
  const off=()=>button("Sluk skærm"),on=()=>button("Tænd skærm");
  await until(()=>powerPatch&&off()&&!off().disabled&&on()?.disabled,
    "Awake display did not allow only Sleep");
  off().click();
  await until(()=>powerRequests.length===1&&off()?.disabled&&on()?.disabled,
    "Pending Sleep did not fence competing power actions");
  powerPatch({displayPower:"off",clientState:"sleep",chromeRunning:false,
    browserRequested:false,pendingChromeAction:"none",liveStep:"display_sleep_complete"});
  await until(()=>off()?.disabled&&on()&&!on().disabled,
    "Confirmed Sleep did not enable Wake");
  on().click();
  await until(()=>powerRequests.length===2&&on()?.disabled&&off()?.disabled,
    "Pending Wake did not fence competing power actions");
  powerPatch({displayPower:"on",clientState:"normal",pendingChromeAction:"none",
    liveStep:"display_wake_complete",chromeRunning:false,browserRequested:false});
  await until(()=>off()&&!off().disabled&&on()?.disabled,
    "Confirmed Wake did not restore awake controls");
  require(powerRequests.join(",")==="sleep,wakeup","Display-only commands differed");
  powerPatch({clientOnline:false});
  await until(()=>off()?.disabled&&on()?.disabled,"Offline client allowed power action");
  require(powerRequests.length===2,"State projection itself issued a power command");
  mark("control_room_display_sleep_wake_buttons_pending_and_confirmed");
}
async function proveControlRoom(){
  render(ControlRoomFixture);
  const tab=label=>findText('[role="tab"]',new RegExp("^"+label+"$"),rootNode);
  const selectTab=async label=>{
    const el=await until(()=>tab(label),"Control Room tab missing: "+label);
    el.click();
    await until(()=>el.getAttribute("aria-selected")==="true","Control Room tab did not select: "+label);
  };
  await until(()=>tab("Diagnostik")&&controlRoomPatch,"Synthetic superadmin Control Room did not authenticate");
  await selectTab("System");
  await until(()=>text().includes("Opdateringer")&&text().includes("2 pakker klar")&&
    text().includes("1 firmwareopdatering klar")&&text().includes("Ingen tilgængelig opdatering"),
    "Current system and update inventory not rendered");
  require(button("Installer Ubuntu-opdateringer")&&!button("Installer Ubuntu-opdateringer").disabled&&
    button("Installer firmwareopdateringer")&&!button("Installer firmwareopdateringer").disabled,
    "Current update actions missing");
  controlRoomPatch({presence:{is_online:false,system:{is_online:false}},
    ubuntu_update_inventory:{state:"stale",update_count:2,error:null},
    firmware:{...controlRoomInitial.firmware,stale:true}});
  await until(()=>text().includes("Offline")&&text().includes("Firmwarestatus forældet")&&
    !text().includes("2 pakker klar"),"Offline/stale inventory retained live labels");
  require(!button("Installer Ubuntu-opdateringer")||button("Installer Ubuntu-opdateringer").disabled,
    "Stale APT inventory enabled installation");
  require(!button("Installer firmwareopdateringer")||button("Installer firmwareopdateringer").disabled,
    "Stale firmware inventory enabled installation");
  mark("control_room_system_updates_current_and_stale_fail_closed");
  await selectTab("Netværk");
  await until(()=>text().includes("Senest rapporteret · ikke aktuel"),"Offline network incorrectly presented as current");
  controlRoomPatch({presence:controlRoomInitial.presence});
  await until(()=>text().includes("Forbundet")&&text().includes("192.0.2.23"),"Fresh network projection not rendered");
  controlRoomPatch({network_status:"no_network",network_has_connection:false});
  await until(()=>text().includes("Ingen forbindelse"),"Lost network not rendered");
  mark("control_room_network_projection_updates_without_remount");
  await selectTab("Konfiguration");
  const url=()=>field(rootNode,"Kiosk URL");
  const refresh=()=>field(rootNode,"Automatisk browser refresh (sek.)");
  await until(()=>url()?.value===controlRoomInitial.kiosk_url&&refresh()?.value==="900",
    "Configuration projection missing");
  await setInput(url(),"https://synthetic.invalid/draft");
  await until(()=>button("Gem kioskvisning")&&!button("Gem kioskvisning").disabled,
    "Edited configuration did not enable explicit save");
  controlRoomPatch({kiosk_url:"https://synthetic.invalid/new",browser_refresh_interval_sec:1200});
  await until(()=>refresh()?.value==="1200","Unedited configuration ignored current projection");
  require(url()?.value==="https://synthetic.invalid/draft","Incoming projection erased unsaved draft");
  const cancel=button("Fortryd");
  require(cancel,"Explicit configuration draft reset missing");
  cancel.click();
  await until(()=>url()?.value==="https://synthetic.invalid/new"&&button("Gem kioskvisning")?.disabled,
    "Configuration reset did not return to current baseline");
  mark("control_room_configuration_draft_and_current_projection");
  controlRoomPatch({network_status:"ok",network_has_connection:true,
    ubuntu_update_inventory:controlRoomInitial.ubuntu_update_inventory,firmware:controlRoomInitial.firmware});
  await selectTab("Diagnostik");
  await until(()=>button("Vis driftsoplysninger"),"Diagnostics did not render");
  button("Vis driftsoplysninger").click();
  await until(()=>text().includes("Medieaktivitet verificeret"),"Generation-bound diagnostic response not rendered");
  require(!text().includes("Kunne ikke hente Livestream-diagnostik"),"Diagnostics read failed");
  mark("control_room_diagnostics_generation_bound_read");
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
  await proveDesktopSession();
  await proveControlRoom();
  await proveDisplayPower();
  root.unmount();
  clearAuthToken();
  result.dataset.state="passed";
  result.textContent=JSON.stringify({scope:"isolated_synthetic_browser",checks:done,physical_acceptance:false});
}
run().catch(error=>{
  result.dataset.state="failed";
  result.textContent=JSON.stringify({scope:"isolated_synthetic_browser",checks:done,error:String(error.message||error),physical_acceptance:false});
});
