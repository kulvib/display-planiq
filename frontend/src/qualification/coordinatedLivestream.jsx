// Isolated build entry, not a production route or human login.
// The actual agent owns every credential and the dedicated local adapter.
import React,{useEffect,useRef,useState} from "react";
import {createRoot} from "react-dom/client";
import Hls from "hls.js";
import useDesktopLivestreamSession from "../pages/clientdetailspage/useDesktopLivestreamSession.js";
import {createLivestreamViewerLease,createHlsReserveController,
  rememberDesktopLivestreamPresentation} from "../pages/clientdetailspage/livestreamBrowserTiming.mjs";
import {bindLivestreamFrameObservation,LIVE_FRAME_MAX_AGE_MS} from "../pages/clientdetailspage/livestreamFrameObservation.mjs";
import DesktopLivestreamRestartOverlay from "../pages/clientdetailspage/DesktopLivestreamRestartOverlay.jsx";

const VIEWER=/^cf-viewer-v3-[a-f0-9]{32}-[a-f0-9]{32}$/;
const GENERATION=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PRESENCE=/^desktop_(visible|hidden):[0-9]{1,9}$/;
const LEAVE=new Set(["desktop_hidden_timeout","desktop_absolute_timeout","qualification_closed"]);
function localDocument(){
  return location.protocol==="http:"&&location.hostname==="localhost"&&Boolean(location.port)&&
    location.pathname==="/coordinated-livestream.html"&&!location.search&&!location.hash&&
    !location.username&&!location.password&&window.crossOriginIsolated;
}
async function request(operation,id,source){
  if(!localDocument()||!VIEWER.test(id)||
      !(operation==="heartbeat"&&PRESENCE.test(source)||operation==="leave"&&LEAVE.has(source)))
    throw Error("Invalid local viewer request");
  const response=await fetch("/coordinated/viewer",{method:"POST",credentials:"omit",redirect:"error",
    cache:"no-store",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({operation,viewer_id:id,source}),signal:AbortSignal.timeout(8000)});
  if(!response.ok||response.url!==location.origin+"/coordinated/viewer"||
      !/^application\/json(?:;|$)/i.test(response.headers.get("content-type")||""))
    throw Error("Local viewer unavailable");
  const raw=await response.text();
  if(raw.length>1024)throw Error("Local viewer response exceeds bound");
  const value=JSON.parse(raw);
  if(!value||value.viewer_id!==id)throw Error("Local viewer identity differs");
  if(operation==="leave"){
    if(Object.keys(value).sort().join(",")!=="retired,viewer_id"||value.retired!==true)
      throw Error("Local retirement differs");
  }else if(Object.keys(value).sort().join(",")!=="generation_id,generation_state,viewer_id"||
      !(value.generation_id===null&&value.generation_state===null||
        GENERATION.test(value.generation_id)&&["starting","running"].includes(value.generation_state))){
    throw Error("Local generation differs");
  }
  return value;
}

function CoordinatedLivestream(){
  const video=useRef(null),leaseRef=useRef(null),retireRef=useRef(null),frame=useRef(null);
  const [contact,setContact]=useState(null);
  const [observed,setObserved]=useState(null);
  const [presentation,setPresentation]=useState(null);
  const [recovery,setRecovery]=useState(0);
  const [failed,setFailed]=useState(false);
  const desktop=useDesktopLivestreamSession(true,"coordinated",true,
    reason=>retireRef.current?.(reason));
  const {active,expired,revision,canView,viewerId,presenceSource,restart}=desktop;

  useEffect(()=>{
    if(!active)return undefined;
    let disposed=false,ready=false;
    const lease=createLivestreamViewerLease({
      makeId:viewerId,lateSource:"qualification_closed",
      leave:(id,source)=>request("leave",id,source)
    });
    leaseRef.current=lease;
    function remember(){
      const next=rememberDesktopLivestreamPresentation(video.current,frame.current);
      if(next){frame.current=next;setPresentation(next);}
    }
    function retire(reason){
      remember();
      lease.retire(LEAVE.has(reason)?reason:"qualification_closed");
      setContact(null);
      setObserved(null);
    }
    retireRef.current=retire;
    function beat(transition=false){
      if(disposed||!canView(revision)||document.visibilityState==="hidden"&&!transition)return;
      if(document.visibilityState!=="hidden")lease.activate();
      void lease.heartbeat(id=>request("heartbeat",id,presenceSource()),value=>{
        if(disposed||!canView(revision))return;
        ready=value.generation_state==="running";
        setContact(value);
        setFailed(false);
      },()=>{if(!disposed)setFailed(true);},{replace:transition});
    }
    const change=()=>beat(true);
    const focus=()=>beat();
    const pagehide=()=>retire("qualification_closed");
    if(document.visibilityState==="visible")beat();
    const pendingTimer=window.setInterval(()=>{if(!ready)beat();},3000);
    const heartbeatTimer=window.setInterval(()=>{if(ready)beat();},25000);
    document.addEventListener("visibilitychange",change);
    window.addEventListener("focus",focus);
    window.addEventListener("pagehide",pagehide);
    return ()=>{
      disposed=true;
      window.clearInterval(pendingTimer);
      window.clearInterval(heartbeatTimer);
      document.removeEventListener("visibilitychange",change);
      window.removeEventListener("focus",focus);
      window.removeEventListener("pagehide",pagehide);
      lease.retire("qualification_closed");
      if(leaseRef.current===lease){leaseRef.current=null;retireRef.current=null;}
    };
  },[active,revision,canView,viewerId,presenceSource]);

  const id=contact?.viewer_id;
  const generation=contact?.generation_id;
  const running=contact?.generation_state==="running";
  useEffect(()=>{
    if(!active||!running||!id||!generation||!canView(revision))return undefined;
    if(!Hls.isSupported()){setFailed(true);return undefined;}
    const element=video.current;
    let disposed=false;
    const observer=bindLivestreamFrameObservation(element,{
      maxFrameAgeMs:LIVE_FRAME_MAX_AGE_MS,onObservation:value=>{if(!disposed)setObserved(value);}
    });
    const hls=new Hls({enableWorker:true,lowLatencyMode:false,liveSyncDurationCount:3,
      initialLiveManifestSize:3,maxBufferLength:12,maxMaxBufferLength:32,backBufferLength:12,
      maxLiveSyncPlaybackRate:1});
    const reserve=createHlsReserveController(element);
    reserve.bindLiveVisibility(hls,document,Hls.Events.LEVEL_UPDATED,{
      onFailure:()=>{if(!disposed)setRecovery(value=>value+1);}
    });
    hls.on(Hls.Events.BUFFER_APPENDED,()=>reserve.pump());
    hls.on(Hls.Events.MANIFEST_PARSED,()=>reserve.pump());
    hls.on(Hls.Events.LEVEL_LOADED,(_event,data)=>{
      reserve.setTargetDuration(data?.details?.targetduration);
    });
    hls.on(Hls.Events.ERROR,(_event,data)=>{if(data?.fatal&&!disposed)setFailed(true);});
    hls.on(Hls.Events.MEDIA_ATTACHED,()=>{
      if(!disposed)hls.loadSource("/coordinated/media/"+id+"/index.m3u8");
    });
    element.muted=true;element.playsInline=true;
    hls.attachMedia(element);
    return ()=>{
      disposed=true;
      observer.dispose();reserve.dispose();hls.destroy();
      element.pause();element.removeAttribute("src");element.load();
      setObserved(null);
    };
  },[active,running,id,generation,revision,recovery,canView]);

  const phase=expired?"expired":!active?"inactive":failed?"failed":
    observed?.progressed?"playing":"waiting";
  return <main data-testid="coordinated-livestream" data-phase={phase}
    data-viewer-id={active&&id||""} data-generation-id={active&&generation||""}
    style={{position:"relative",width:"100vw",height:"100vh",background:"#000",overflow:"hidden"}}>
    <video id="coordinated-video" ref={video} muted playsInline
      style={{width:"100%",height:"100%",objectFit:"contain"}}/>
    {expired&&<DesktopLivestreamRestartOverlay frame={presentation?.frame??null}
      onRestart={()=>{if(restart()){setFailed(false);setContact(null);setObserved(null);}}}/>}
  </main>;
}
if(localDocument()){
  createRoot(document.getElementById("root")).render(<CoordinatedLivestream/>);
}
